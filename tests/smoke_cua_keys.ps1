# Run the actual key-file functions against disposable files. No SSH or registry changes.
$ErrorActionPreference = 'Stop'
$source = Join-Path (Split-Path -Parent $PSScriptRoot) 'remote_access.ps1'
$errors = $null
$tree = [Management.Automation.Language.Parser]::ParseFile($source, [ref]$null, [ref]$errors)
if ($errors) { throw $errors[0] }
foreach ($name in 'Get-DeploymentKeyRows', 'Write-DeploymentKeyLines', 'Add-DeploymentKey', 'Update-DeploymentKeys') {
    $functionNode = $tree.Find({
        param($node)
        $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    }, $false)
    if (!$functionNode) { throw "Missing function $name" }
    . ([scriptblock]::Create($functionNode.Extent.Text))
}

$account = 'wbsm-fixture'
$sshData = Join-Path ([IO.Path]::GetTempPath()) ('wbsm-cua-keys-' + [Guid]::NewGuid().ToString('N'))
$registry = $sshData
$keyFile = Join-Path $sshData 'wbsm-deploy_authorized_keys'
$script:revision = ''
$script:denyWrite = $false

function Ensure-DeploymentKeyFile($Sid) { return $keyFile }
function New-ItemProperty($LiteralPath, $Name, $PropertyType, [switch]$Force, $Value) {
    if ($LiteralPath -ne $sshData -or $Name -ne 'DesktopGrantRevision' -or
        $PropertyType -ne 'String' -or !$Force -or $Value -notmatch '^[a-f0-9]{32}$') {
        throw 'Unexpected registry request'
    }
    if ($script:denyWrite) { throw 'Revision write denied' }
    $script:revision = $Value
}

[IO.Directory]::CreateDirectory($sshData) | Out-Null
try {
    $first = 'ssh-ed25519 AQID first'
    $second = 'ssh-ed25519 BAUG second'
    [IO.File]::WriteAllLines($keyFile, [string[]]@($first))
    $fingerprint = (Get-DeploymentKeyRows @($second)).fingerprint
    Add-DeploymentKey $second 'fixture' $fingerprint | Out-Null
    $afterAdd = $script:revision
    if (!$afterAdd -or [IO.File]::ReadAllLines($keyFile).Count -ne 2) { throw 'Grant not invalidated' }
    Add-DeploymentKey $second 'fixture' $fingerprint | Out-Null
    $list = Update-DeploymentKeys @{ account=$account; action='key-list' }
    if ($list.keys.Count -ne 2 -or $script:revision -ne $afterAdd) { throw 'Read/duplicate changed the grant' }
    $request = @{ account=$account; action='key-revoke'; fingerprint=$fingerprint; keepOne=$true }
    $script:denyWrite = $true
    try {
        Update-DeploymentKeys $request | Out-Null
        throw 'Expected denied revision write'
    } catch {
        if ($_.Exception.Message -ne 'Revision write denied') { throw }
    }
    if ([IO.File]::ReadAllLines($keyFile).Count -ne 2) { throw 'Keys changed without revising the grant' }
    $script:denyWrite = $false
    $remaining = Update-DeploymentKeys $request
    if ($remaining.keys.Count -ne 1 -or $script:revision -eq $afterAdd) { throw 'Revoke did not invalidate grant' }
    if ([IO.File]::ReadAllText($keyFile).Trim() -ne $first) { throw 'Wrong key revoked' }
    'SSH add, duplicate, list, denied revision write and selective revoke passed'
} finally {
    if ([IO.File]::Exists($keyFile)) { [IO.File]::Delete($keyFile) }
    [IO.Directory]::Delete($sshData)
}
