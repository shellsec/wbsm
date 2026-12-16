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
    $base=[IO.File]::ReadAllText($config)
    $enable=@{enabled=$true;account=$account}
    $disable=@{enabled=$false;account=$account}
    foreach ($directive in @('', 'PermitOpen *:22','PermitOpen none')) {
        [IO.File]::WriteAllText($config,($directive+[Environment]::NewLine+$base))
        try { Set-WbsmForwarding $enable $account; throw 'Unexpected approval' }
        catch { if ($_.Exception.Message -notmatch 'No approved destinations|PermitOpen must') { throw } }
    }
    [IO.File]::WriteAllText($config,$base)
    $script:saved.Forwarding='{"mode":"custom","ports":[8080,443],"share":false}'
    foreach ($policyName in @('custom','approved')) {
        if ($policyName -eq 'approved') {
            [IO.File]::WriteAllText($config,('PermitOpen 127.0.0.1:443 localhost:8765'+[Environment]::NewLine+$base))
        }
        foreach ($request in @($enable,$disable,$enable)) {
            $result=Set-WbsmForwarding $request $account
            $current=[IO.File]::ReadAllText($config)
            $policy=Get-ForwardPolicy ([regex]::Match($current,$managedBlock).Value) $sshd $config
            $expected=if ($request.enabled) { $policyName } else { 'disabled' }
            if ($policy.mode -ne $expected) { throw "Policy not preserved: $current" }
            if ($policy.mode -eq 'custom' -and $policy.share) { throw 'Privacy setting lost' }
            Write-Host "$expected verified"
        }
        $script:fail=$true
        try { Set-WbsmForwarding $disable $account; throw 'Expected error' }
        catch { if ($_.Exception.Message -ne 'Simulated restart error') { throw } }
        if ($current -cne [IO.File]::ReadAllText($config)) { throw 'Rollback failed' }
    }
    [IO.File]::WriteAllText($config,$base)
    $script:saved.Forwarding=$null
    $req=Read-WbsmJson '{"enabled":true,"targets":["localhost:22"],"previous":[]}' 'test'
    $req | Add-Member NoteProperty account $account
    $result=Set-WbsmForwarding $req $account
    if ($result.forwarding.targets[0] -ne 'localhost:22') { throw 'First save failed' }
    try { Set-WbsmForwarding $req $account; throw 'Expected stale edit refusal' }
    catch { if ($_.Exception.Message -notlike 'Targets changed*') { throw } }
    $req.previous=@('localhost:22')
    $req.targets=@('127.0.0.1:8765','localhost:2222')
    $result=Set-WbsmForwarding $req $account
    $null=Set-WbsmForwarding $disable $account
    $result=Set-WbsmForwarding $enable $account
    if ($result.forwarding.targets.Count -ne 2) { throw 'Targets lost' }
    $req.previous=$req.targets
    $req.targets=@()
    $req.enabled=$false
    $result=Set-WbsmForwarding $req $account
    if ($result.forwarding.mode -ne 'disabled') { throw 'Clearing list failed' }
    try { Set-WbsmForwarding $enable $account; throw 'Expected cleared list refusal' }
    catch { if ($_.Exception.Message -notmatch 'No approved destinations') { throw } }
    foreach ($bad in @('*:22','0.0.0.0:22','localhost:*','localhost:0','127.1:22','a:65536','a:22 b:22','-o:22')) {
        try { Assert-ForwardTargets @($bad); throw 'Accepted invalid target' }
        catch { if ($_.Exception.Message -eq 'Accepted invalid target') { throw } }
    }
    [IO.File]::WriteAllText($config,('PermitOpen localhost:443'+[Environment]::NewLine+$base))
    $req.previous=@()
    $req.enabled=$true
    $req.targets=@('localhost:22')
    try { Set-WbsmForwarding $req $account; throw 'Expected global restriction' }
    catch { if ($_.Exception.Message -notmatch 'Target denied by global') { throw } }
    Write-Host 'CRUD and global restrictions verified'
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
