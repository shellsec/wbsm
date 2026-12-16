# Test with a disposable host key, real OpenSSH parser, mock registry and service.
$ErrorActionPreference='Stop'
$source=[IO.File]::ReadAllText((Join-Path $PSScriptRoot '..\remote_access.ps1'))
[void][scriptblock]::Create($source)
$source=$source.Replace("`r`n","`n")
$definitions=$source.Substring($source.IndexOf('$ErrorActionPreference'))
. ([scriptblock]::Create($definitions.Substring(0,$definitions.IndexOf("try {`n    "+'$request = Read-WbsmJson'))))
$sshData=Join-Path ([IO.Path]::GetTempPath()) ("wbsm-forward-" + [guid]::NewGuid())
[void][IO.Directory]::CreateDirectory($sshData)
$bin="$env:ProgramFiles\OpenSSH"
$sshd="$bin\sshd.exe"
$account=$env:USERNAME.ToLowerInvariant()
$registry='mock'
$script:saved=[pscustomobject]@{ConnectionInfo=(@{account=$account;enabled=$true}|ConvertTo-Json);Forwarding=$null}
function Get-CimInstance { return [pscustomobject]@{State='Running';PathName=$sshd} }
function Get-ItemProperty { return $script:saved }
function Set-ItemProperty($LiteralPath,$Name,$Value) { $script:saved.$Name=$Value }
function New-ItemProperty($LiteralPath,$Name,$PropertyType,[switch]$Force,$Value) { $script:saved.$Name=$Value }
function Save-ConnectionInfo($Info) { $script:saved.ConnectionInfo=($Info | ConvertTo-Json -Depth 5) }
function Get-Service { return @{Status='Running'} }
function Restart-Service { if ($script:fail) { $script:fail=$false; throw 'Simulated restart error' } }
try {
    $key=Join-Path $sshData 'host'
    & "$bin\ssh-keygen.exe" -q -t ed25519 -N '""' -f $key
    if ($LASTEXITCODE) { throw 'Key generation failed' }
    $config=Join-Path $sshData 'sshd_config'
    [IO.File]::WriteAllText($config,("HostKey `"$($key.Replace('\','/'))`"`n$marker`nMatch User $account`n    DisableForwarding yes`n$endMarker`n"))
    foreach ($json in @('{"mode":"api","ports":[8765],"share":true}','{"mode":"custom","ports":[8080,443,443],"share":false}','{"mode":"disabled","ports":[],"share":true}')) {
        $request=Read-WbsmJson $json 'test'
        $request | Add-Member NoteProperty account $account
        $result=Set-WbsmForwarding $request $account
        $current=[IO.File]::ReadAllText($config)
        $policy=Get-ForwardPolicy ([regex]::Match($current,$managedBlock).Value)
        if ($policy.mode -ne $request.mode -or $policy.share -ne $request.share) { throw "Policy not preserved: $current" }
        if ($request.mode -eq 'api') {
            $script:fail=$true
            try { Set-WbsmForwarding @{mode='disabled';ports=@();share=$true;account=$account} $account; throw 'Expected error' }
            catch { if ($_.Exception.Message -ne 'Simulated restart error') { throw } }
            if ($current -cne [IO.File]::ReadAllText($config)) { throw 'Rollback failed' }
        }
        Write-Host "$($policy.mode) verified"
    }
    foreach ($bad in @('any','-1','127.0.0.1:22',0,65536,$true)) {
        try { New-ForwardPolicy 'custom' @($bad) $true; throw 'Accepted invalid port' }
        catch { if ($_.Exception.Message -notlike 'Invalid forwarding*') { throw } }
    }
} finally {
    foreach ($file in @('host','host.pub','sshd_config','wbsm-forwarding.log','wbsm-forwarding.bak')) {
        $path=Join-Path $sshData $file
        if ([IO.File]::Exists($path)) { [IO.File]::Delete($path) }
    }
    [IO.Directory]::Delete($sshData)
}
