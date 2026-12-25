param(
    [Parameter(Mandatory = $true)][string]$RequestPath,
    [Parameter(Mandatory = $true)][string]$ResultPath
)

$ErrorActionPreference = 'Stop'
$account = 'wbsm-deploy'
$description = 'WindowsBatchScriptManager remote access'
$sshData = Join-Path $env:ProgramData 'ssh'
$marker = "# BEGIN WindowsBatchScriptManager remote access"
$endMarker = '# END WindowsBatchScriptManager remote access'
$managedBlock = '(?ms)^' + [regex]::Escape($marker) + '\r?\n.*?^' + [regex]::Escape($endMarker) + '(?=\r?$)'
$systemDirectory = [Environment]::SystemDirectory
$registry = 'HKLM:\SOFTWARE\WindowsBatchScriptManager\RemoteAccess'
$firewallDescription = 'Managed by WindowsBatchScriptManager remote access'
$sftpAuditOptions = ' -f LOCAL0 -l INFO'
$sftpAuditMarker = '# WBSM SFTP file audit'

function Invoke-Checked([string]$Program, [string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'
    $output = & $Program @Arguments 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "$Program failed ($LASTEXITCODE): $($output -join ' ')"
    }
    $output
}

function Get-SshAudit {
    $logDir = Join-Path $sshData 'logs'
    $config = Join-Path $sshData 'sshd_config'
    $enabled = (Test-Path -LiteralPath $config -PathType Leaf) -and
        ([IO.File]::ReadAllText($config) -match ('(?m)^' + [regex]::Escape($sftpAuditMarker) + '\r?$'))
    $events = @()
    $eventError = $null
    try {
        $events = @(Get-WinEvent -LogName 'OpenSSH/Operational' -MaxEvents 80 -ErrorAction Stop |
            ForEach-Object { '{0:s}  {1}' -f $_.TimeCreated, $_.Message })
    } catch {
        if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { $eventError = $_.Exception.Message }
    }
    $files = @()
    if (Test-Path -LiteralPath $logDir -PathType Container) {
        $files = @(Get-ChildItem -LiteralPath $logDir -Filter '*.log' -File |
            Sort-Object LastWriteTime -Descending | Select-Object -First 4 |
            ForEach-Object {
                @{ name = $_.Name; lines = @(Get-Content -LiteralPath $_.FullName -Tail 80) }
            })
    }
    $audit = Join-Path $sshData 'wbsm-forwarding.log'
    if (Test-Path -LiteralPath $audit) { $events = @((Get-Content -LiteralPath $audit -Encoding UTF8 -Tail 30)) + @($events) }
    return @{ sftpAudit = [bool]$enabled; events = $events; eventError = $eventError; files = $files; logDirectory = $logDir }
}

function Set-SftpAudit([bool]$Enabled) {
    $service = Get-CimInstance Win32_Service -Filter "Name='sshd'"
    if (-not $service -or $service.PathName -notmatch '^\s*"?(.+?sshd\.exe)"?\s*$') {
        throw 'Start or install standard OpenSSH before changing SFTP logging.'
    }
    $sshd = [Environment]::ExpandEnvironmentVariables($Matches[1])
    $config = Join-Path $sshData 'sshd_config'
    $original = [IO.File]::ReadAllBytes($config)
    $settings = [IO.File]::ReadAllText($config)
    $subsystem = '(?im)^([ \t]*Subsystem[ \t]+sftp[ \t]+(?:"[^"\r\n]+[\\/]sftp-server\.exe"|sftp-server(?:\.exe)?))'
    $owned = $subsystem + [regex]::Escape($sftpAuditOptions) + '([ \t]*)\r?\n' + [regex]::Escape($sftpAuditMarker) + '(?=\r?$)'
    if ($settings -match '(?im)^[ \t]*Include[ \t]+') {
        throw 'Manage SFTP logging manually when sshd_config uses Include.'
    }
    if ($settings -match $owned) {
        if ($Enabled) { return }
        $candidate = [regex]::Replace($settings, $owned, '$1$2')
    } else {
        if ($settings -match [regex]::Escape($sftpAuditMarker)) {
            throw 'The WBSM SFTP logging configuration was changed externally.'
        }
        if (-not $Enabled) { return }
        $stock = $subsystem + '([ \t]*)(?=\r?$)'
        if ([regex]::Matches($settings, $stock).Count -ne 1 -or
            [regex]::Matches($settings, '(?im)^[ \t]*Subsystem[ \t]+sftp[ \t]+').Count -ne 1) {
            throw 'SFTP has a custom subsystem or logging configuration. Manage its settings manually.'
        }
        $candidate = [regex]::Replace($settings, $stock, ('$1' + $sftpAuditOptions + '$2' + [Environment]::NewLine + $sftpAuditMarker))
    }
    $restartAttempted = $false
    try {
        [IO.File]::WriteAllText($config, $candidate)
        Invoke-Checked $sshd @('-t', '-f', $config) | Out-Null
        if ($service.State -eq 'Running') {
            $restartAttempted = $true
            Restart-Service sshd -ErrorAction Stop
            (Get-Service sshd).WaitForStatus('Running', [TimeSpan]::FromSeconds(20))
        }
    } catch {
        $failure = $_.Exception.Message
        try {
            [IO.File]::WriteAllBytes($config, $original)
            if ($restartAttempted) { Restart-Service sshd -ErrorAction Stop }
        } catch {
            throw "$failure (Configuration rollback failed: $($_.Exception.Message))"
        }
        throw $failure
    }
}

function New-ForwardPolicy($Mode, $Ports, $Share) {
    if ($Mode -isnot [string] -or $Mode -cnotin 'disabled','api','custom' -or $Share -isnot [bool]) { throw 'Invalid forwarding policy.' }
    $values = @($Ports | Where-Object { $null -ne $_ })
    if ($values.Count -gt 32 -or ($Mode -eq 'disabled' -and $values.Count) -or
        ($Mode -eq 'api' -and $values.Count -ne 1) -or ($Mode -eq 'custom' -and !$values.Count)) {
        throw 'Invalid forwarding port count.'
    }
    foreach ($p in $values) {
        if (($p -isnot [int] -and $p -isnot [long]) -or $p -lt 1 -or $p -gt 65535) { throw 'Invalid forwarding port.' }
    }
    return @{ mode=$Mode; ports=@($values | Sort-Object -Unique); share=$Share }
}

function Assert-ForwardTargets($Targets) {
    if ($Targets -isnot [array] -or !$Targets.Count -or $Targets.Count -gt 32) { throw 'Invalid PermitOpen policy.' }
    $seen = @{}
    foreach ($target in $Targets) {
        if ($target -isnot [string] -or $target -cnotmatch '\A([a-zA-Z0-9.-]{1,253}):([1-9][0-9]{0,4})\z' -or [int]$Matches[2] -gt 65535) {
            throw 'PermitOpen must specify individual hosts and ports.'
        }
        $name = $Matches[1]
        if ($seen.ContainsKey($target) -or $name -in 'any','none') { throw 'Invalid or duplicate forwarding target.' }
        $seen[$target] = $true
        if ($name -match '^[0-9.]+$') {
            $ip = $null
            if (![Net.IPAddress]::TryParse($name,[ref]$ip) -or $ip.ToString() -cne $name -or $name -eq '0.0.0.0') {
                throw 'Invalid destination IPv4 address.'
            }
        } else {
            foreach ($label in $name.Split('.')) {
                if ($label -notmatch '^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$') { throw 'Invalid destination host.' }
            }
        }
    }
}

function Get-ApprovedForwarding($Program, $Config, $Saved) {
    $globalSettings = Invoke-Checked $Program @('-T','-f',$Config)
    $rules = @($globalSettings | Where-Object { $_ -match '^permitopen\s+' })
    if ($rules.Count -ne 1) { throw 'No forwarding policy. Check PermitOpen.' }
    $value = ($rules[0] -replace '^permitopen\s+', '').Trim()
    $prior = if ($Saved) { Read-WbsmJson $Saved 'Forwarding' }
    if ($prior.managed -eq $true) {
        if (!$prior.targets.Count) { throw 'No approved destinations.' }
        Assert-ForwardTargets $prior.targets
        if ($value -ne 'any') {
            $limit = @($value -split '\s+')
            foreach ($target in $prior.targets) {
                if ($limit -cnotcontains $target) { throw 'Target denied by global PermitOpen policy.' }
            }
        }
        return @{ mode='approved'; managed=$true; targets=@($prior.targets); share=[bool]$prior.share }
    }
    if ($value -eq 'any') {
        if ($prior.mode -in 'api','custom') { return New-ForwardPolicy $prior.mode $prior.ports $prior.share }
        throw 'No approved destinations.'
    }
    $targets = @($value -split '\s+')
    Assert-ForwardTargets $targets
    return @{ mode='approved'; targets=$targets; share=$true }
}

function Get-ForwardLines($Policy) {
    if ($Policy.mode -eq 'disabled') { return '    DisableForwarding yes' }
    $targets = if ($Policy.mode -eq 'approved') { $Policy.targets -join ' ' }
               else { @($Policy.ports | ForEach-Object { "127.0.0.1:$_" }) -join ' ' }
    return @('    DisableForwarding no','    AllowTcpForwarding local','    AllowAgentForwarding no',
        '    AllowStreamLocalForwarding no','    X11Forwarding no',"    PermitOpen $targets") -join [Environment]::NewLine
}

function Get-ForwardPolicy($Block, $sshd, $config) {
    $default = New-ForwardPolicy 'disabled' @() $true
    if (!$Block) { return $default }
    $raw = (Get-ItemProperty -LiteralPath $registry -Name Forwarding -ErrorAction SilentlyContinue).Forwarding
    if (!$raw) { return $default }
    $saved = Read-WbsmJson $raw 'Forwarding'
    if ($saved.mode -eq 'approved') {
        if ($Block -match '(?im)^ +DisableForwarding yes\r?$') { return $default }
        $policy = Get-ApprovedForwarding $sshd $config $raw
    } else {
        $policy = New-ForwardPolicy $saved.mode $saved.ports $saved.share
    }
    if (!$Block.Replace("`r`n","`n").Contains((Get-ForwardLines $policy).Replace("`r`n","`n"))) { return $default }
    return $policy
}

function Assert-ForwardPolicy($Effective, $Policy) {
    foreach ($line in ((Get-ForwardLines $Policy) -split '\r?\n')) {
        $pattern = [regex]::Escape($line.Trim())
        if ($Effective -notmatch "(?im)^$pattern\r?$") { throw "OpenSSH forwarding conflict: $line" }
    }
}

function Set-WbsmForwarding($Request, $Account) {
    if ($Request.enabled -isnot [bool]) { throw 'Expected a forwarding toggle.' }
    $service = Get-CimInstance Win32_Service -Filter "Name='sshd'"
    if ($service.State -ne 'Running' -or $service.PathName -notmatch '^\s*"?(.+?sshd\.exe)"?\s*$') {
        throw 'Start standard OpenSSH first.'
    }
    $sshd = [Environment]::ExpandEnvironmentVariables($Matches[1])
    $saved = Get-ItemProperty -LiteralPath $registry
    $info = Read-WbsmJson $saved.ConnectionInfo 'ConnectionInfo'
    if (!$info.enabled -or $info.account -ne $Account -or $Request.account -ne $Account) { throw 'Refresh the managed account first.' }
    $config = Join-Path $sshData 'sshd_config'
    $original = [IO.File]::ReadAllBytes($config)
    $settings = [IO.File]::ReadAllText($config)
    $blocks = [regex]::Matches($settings,$managedBlock)
    if ($blocks.Count -ne 1 -or $settings -match '(?im)^\s*Include\s') { throw 'Expected one managed block without Include.' }
    $record = $saved.Forwarding
    $editing = $null -ne $Request.targets
    if ($editing) {
        if ($Request.targets -isnot [array] -or $Request.enabled -ne [bool]$Request.targets.Count) { throw 'Invalid target selection.' }
        $prior = if ($record) { Read-WbsmJson $record 'Forwarding' }
        $existing = if ($prior.mode -in 'api','custom') { $prior.ports | ForEach-Object { "127.0.0.1:$_" } }
                    else { $prior.targets }
        if (($existing -join ',') -cne ($Request.previous -join ',')) { throw 'Targets changed. Refresh before editing.' }
        $record = @{ managed=$true; mode='approved'; targets=@($Request.targets); share=($prior.share -ne $false) } | ConvertTo-Json -Compress
    }
    $policy = if ($Request.enabled) { Get-ApprovedForwarding $sshd $config $record }
              else { New-ForwardPolicy 'disabled' @() $true }
    $old = $blocks[0].Value
    $userPattern = [regex]::Escape($Account)
    if ($old -notmatch "(?im)^Match User $userPattern\r?$" -or [regex]::Matches($old,'(?im)^\s*Match\s').Count -ne 1) {
        throw 'Unexpected managed account block.'
    }
    $pattern = '(?im)^[ \t]*(?:DisableForwarding|AllowTcpForwarding|AllowAgentForwarding|AllowStreamLocalForwarding|X11Forwarding|PermitOpen)[ \t]+[^\r\n]*\r?\n'
    $clean = [regex]::Replace($old,$pattern,'')
    $new = $clean.Replace($endMarker, ((Get-ForwardLines $policy) + [Environment]::NewLine + $endMarker))
    $candidate = $settings.Replace($old,$new)
    $restart = $false
    $audit = Join-Path $sshData 'wbsm-forwarding.log'
    $event = "{0:o} {1} account={2} mode={3} scope={4} share={5}" -f [DateTime]::UtcNow,[Security.Principal.WindowsIdentity]::GetCurrent().Name,$Account,$policy.mode,(@($policy.ports + @($policy.targets)) -join ','),$policy.share
    Add-Content -LiteralPath $audit -Encoding UTF8 -Value "$event requested"
    if ([IO.File]::ReadAllText($config) -cne $settings) { throw 'Configuration changed. Refresh and retry.' }
    [IO.File]::WriteAllBytes((Join-Path $sshData 'wbsm-forwarding.bak'),$original)
    try {
        [IO.File]::WriteAllText($config,$candidate)
        Invoke-Checked $sshd @('-t','-f',$config) | Out-Null
        $effective = (Invoke-Checked $sshd @('-T','-f',$config,'-C',"user=$Account,host=localhost,addr=127.0.0.1")) -join "`n"
        Assert-ForwardPolicy $effective $policy
        $restart = $true
        Restart-Service sshd -ErrorAction Stop
        if ((Get-Service sshd).Status -ne 'Running') { throw 'OpenSSH did not start.' }
        $out = @{}
        foreach ($property in $info.PSObject.Properties) { $out[$property.Name] = $property.Value }
        $out.forwarding = $policy
        if ($Request.enabled -or $editing) {
            if (!$editing) { $record = $policy | ConvertTo-Json -Compress }
            New-ItemProperty -LiteralPath $registry -Name Forwarding -PropertyType String -Force -Value $record | Out-Null
        }
        Save-ConnectionInfo $out
        Add-Content -LiteralPath $audit -Encoding UTF8 -Value "$event applied"
        return $out
    } catch {
        $reason = $_.Exception.Message
        [IO.File]::WriteAllBytes($config,$original)
        if ($restart) { Restart-Service sshd -ErrorAction Stop }
        Set-ItemProperty -LiteralPath $registry -Name ConnectionInfo -Value $saved.ConnectionInfo
        if ($saved.Forwarding) { Set-ItemProperty -LiteralPath $registry -Name Forwarding -Value $saved.Forwarding }
        else { Remove-ItemProperty -LiteralPath $registry -Name Forwarding -ErrorAction SilentlyContinue }
        Add-Content -LiteralPath $audit -Encoding UTF8 -Value "$event rolled-back"
        throw $reason
    }
}

function Set-SharedPort($Request) {
    $port = $Request.port
    if (($port -isnot [int] -and $port -isnot [long]) -or $port -lt 1 -or $port -gt 65535) { throw 'Use a port from 1 to 65535.' }
    $json = (Get-ItemProperty -LiteralPath $registry -Name ConnectionInfo).ConnectionInfo
    $saved = Read-WbsmJson $json 'ConnectionInfo'
    if (-not $saved.enabled) { throw 'Enable remote access first.' }
    $service = Get-CimInstance Win32_Service -Filter "Name='sshd'"
    if ($service.State -ne 'Running' -or $service.PathName -notmatch '^\s*"?(.+?sshd\.exe)"?\s*$') {
        throw 'Start the standard OpenSSH service first, or configure a custom service manually.'
    }
    $sshd = [Environment]::ExpandEnvironmentVariables($Matches[1])
    $config = Join-Path $sshData 'sshd_config'
    $original = [IO.File]::ReadAllBytes($config)
    $settings = [IO.File]::ReadAllText($config)
    $effective = (Invoke-Checked $sshd @('-T', '-f', $config)) -join "`n"
    $oldPorts = @([regex]::Matches($effective, '(?m)^port (\d+)\r?$') | ForEach-Object { [int]$_.Groups[1].Value })
    if ($oldPorts.Count -ne 1 -or $oldPorts[0] -ne $Request.previousPort) {
        throw 'The effective OpenSSH port changed or has multiple values. Review the service configuration before continuing.'
    }
    if ($port -eq $oldPorts[0]) { return $saved }
    if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) {
        throw "TCP port $port is already in use."
    }
    if ($settings -match '(?im)^\s*Include\s') {
        throw 'Configure ports manually when sshd_config uses Include.'
    }
    $directive = '(?im)^[ \t]*Port[ \t]+[^\r\n]*'
    $candidate = if ($settings -match $directive) {
        [regex]::Replace($settings, $directive, "Port $port")
    } else { "Port $port" + [Environment]::NewLine + $settings }
    $ruleName = 'WBSM-OpenSSH-In-TCP'
    $rule = Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
    if ($rule -and $rule.Description -ne $firewallDescription) {
        $ruleName = 'WBSM-OpenSSH-Managed-Port-In-TCP'
        $rule = Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue
        if ($rule -and $rule.Description -ne $firewallDescription) {
            throw 'Both WBSM firewall rule names are in use by another configuration.'
        }
    }
    $filter = if ($rule) { $rule | Get-NetFirewallPortFilter }
    $oldRulePort = if ($filter) { $filter.LocalPort }
    $createdRule = $false
    $changedRule = $false
    $restartAttempted = $false
    try {
        [IO.File]::WriteAllText($config, $candidate)
        Invoke-Checked $sshd @('-t', '-f', $config) | Out-Null
        $effective = (Invoke-Checked $sshd @('-T', '-f', $config)) -join "`n"
        $effectivePorts = @([regex]::Matches($effective, '(?m)^port (\d+)\r?$') | ForEach-Object { [int]$_.Groups[1].Value })
        if ($effectivePorts.Count -ne 1 -or $effectivePorts[0] -ne $port) { throw 'OpenSSH did not accept a single shared port.' }
        if ($filter) {
            $filter | Set-NetFirewallPortFilter -LocalPort $port | Out-Null
            $changedRule = $true
        } else {
            New-NetFirewallRule -Name $ruleName -DisplayName 'WBSM OpenSSH (local subnet)' -Description $firewallDescription `
                -Direction Inbound -Action Allow -Protocol TCP -LocalPort $port -RemoteAddress LocalSubnet -Program $sshd | Out-Null
            $createdRule = $true
        }
        $restartAttempted = $true
        Restart-Service sshd
        $listening = $false
        for ($i = 0; $i -lt 20; $i++) {
            $service = Get-CimInstance Win32_Service -Filter "Name='sshd'"
            $listeners = @(Get-NetTCPConnection -State Listen -OwningProcess $service.ProcessId -ErrorAction SilentlyContinue)
            if ($service.State -eq 'Running' -and $listeners.Count -and
                -not ($listeners | Where-Object LocalPort -ne $port)) { $listening = $true; break }
            Start-Sleep -Milliseconds 250
        }
        if (-not $listening) { throw "OpenSSH did not listen exclusively on TCP port $port." }
        $info = @{}
        foreach ($property in $saved.PSObject.Properties) { $info[$property.Name] = $property.Value }
        $info.ports = @($port)
        Save-ConnectionInfo $info
        return $info
    } catch {
        $failure = $_.Exception.Message
        $rollbackErrors = @()
        try { [IO.File]::WriteAllBytes($config, $original) } catch { $rollbackErrors += $_.Exception.Message }
        try {
            if ($createdRule) { Remove-NetFirewallRule -Name $ruleName }
            if ($changedRule) { Get-NetFirewallRule -Name $ruleName | Get-NetFirewallPortFilter | Set-NetFirewallPortFilter -LocalPort $oldRulePort | Out-Null }
        } catch { $rollbackErrors += $_.Exception.Message }
        try {
            if ($restartAttempted) {
                if ((Get-Service sshd).Status -eq 'Running') { Restart-Service sshd }
                else { Start-Service sshd }
            }
        } catch { $rollbackErrors += $_.Exception.Message }
        if ($rollbackErrors.Count) { throw "$failure Rollback incomplete: $($rollbackErrors -join '; ')" }
        throw "$failure The previous SSH configuration was restored."
    }
}

function Write-Result($Value) {
    try {
        $json = ConvertTo-Json -InputObject $Value -Depth 5 -Compress -ErrorAction Stop
    } catch {
        try {
            Add-Type -AssemblyName System.Web.Extensions
            $serializer = New-Object System.Web.Script.Serialization.JavaScriptSerializer
            $json = $serializer.Serialize($Value)
        } catch {
            throw "Could not serialize remote access result (PowerShell $($PSVersionTable.PSVersion)): $($_.Exception.Message)"
        }
    }
    [IO.File]::WriteAllText($ResultPath, $json)
}

function Save-ConnectionInfo([hashtable]$Info) {
    if (!(Test-Path -LiteralPath $registry)) { New-Item -Path $registry -Force | Out-Null }
    New-ItemProperty -LiteralPath $registry -Name ConnectionInfo -PropertyType String -Force `
        -Value ($Info | ConvertTo-Json -Depth 5 -Compress) | Out-Null
}

function Read-WbsmJson([string]$Json, [string]$Source) {
    try {
        ConvertFrom-Json -InputObject $Json.TrimStart([char]0xFEFF) -ErrorAction Stop
    } catch {
        throw "Invalid JSON in ${Source}: $($_.Exception.Message)"
    }
}

function Get-DirectoryGrants([string]$Sid) {
    $json = (Get-ItemProperty -LiteralPath $registry -Name DirectoryGrants -ErrorAction SilentlyContinue).DirectoryGrants
    if (-not $json) { return }
    $json = ([string]$json).Trim().TrimStart([char]0xFEFF).TrimStart()
    if ($json.StartsWith('[')) {
        # Use an object root for compatibility with older Windows PowerShell.
        $json = '{"grants":' + $json + '}'
    }
    $record = Read-WbsmJson $json 'DirectoryGrants'
    if (-not $record -or -not $record.PSObject.Properties['grants']) {
        throw 'Invalid directory grant record in DirectoryGrants.'
    }
    @($record.grants) | Where-Object { $_.sid -eq $Sid }
}

function New-DirectoryRule([string]$Sid, $Rights) {
    $identity = New-Object Security.Principal.SecurityIdentifier($Sid)
    $rights = [Security.AccessControl.FileSystemRights]$Rights
    New-Object Security.AccessControl.FileSystemAccessRule(
        $identity, $rights, 'ContainerInherit, ObjectInherit', 'None', 'Allow')
}

function Get-DirectoryRights([string]$Permission) {
    if ($Permission -eq 'modify') { 'Modify' } else { 'ReadAndExecute' }
}

function Find-DirectoryRule($Acl, $Rule) {
    $Acl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]) |
        Where-Object { $_.IdentityReference -eq $Rule.IdentityReference -and
            $_.AccessControlType -eq $Rule.AccessControlType -and
            $_.InheritanceFlags -eq $Rule.InheritanceFlags -and $_.PropagationFlags -eq $Rule.PropagationFlags }
}

function Remove-OwnedDirectoryRules($Acl, [string]$Sid, $Grant) {
    $rights = if ($null -ne $Grant.appliedRights) { [int]$Grant.appliedRights } else { Get-DirectoryRights $Grant.permission }
    $rule = New-DirectoryRule $Sid $rights
    $matches = @(Find-DirectoryRule $Acl $rule)
    if ($matches.Count -and ($matches.Count -ne 1 -or $matches[0].FileSystemRights -ne $rule.FileSystemRights)) {
        throw 'The directory permissions changed outside WBSM. Review the ACL before revoking this grant.'
    }
    if (-not $matches.Count) { return }
    $Acl.RemoveAccessRuleSpecific($matches[0])
    if ($null -ne $Grant.originalRights) { $Acl.AddAccessRule((New-DirectoryRule $Sid ([int]$Grant.originalRights))) }
}

function Get-DeploymentDirectoryList($Request, $User) {
    if ($Request.account -ne $User.Name) { throw 'The remote account changed. Refresh and try again.' }
    $sid = [string]$User.SID
    $rows = @{}
    $historyError = $null
    try {
        foreach ($grant in @(Get-DirectoryGrants $sid)) {
            $rows[$grant.path] = @{ path = $grant.path; permission = $grant.permission; source = 'wbsm' }
        }
    } catch {
        $rows.Clear()
        $historyError = $_.Exception.Message
    }
    $unreadableDrives = @()
    foreach ($drive in [IO.DriveInfo]::GetDrives()) {
        if ($drive.DriveType -ne 'Fixed' -or -not $drive.IsReady -or $rows.ContainsKey($drive.Name)) { continue }
        try {
            $acl = Get-Acl -LiteralPath $drive.Name
            $rule = New-DirectoryRule $sid 'ReadAndExecute'
            $rights = 0
            $external = @(Find-DirectoryRule $acl $rule)
            foreach ($existing in $external) { $rights = $rights -bor [int]$existing.FileSystemRights }
            if (-not $rights) { continue }
            $modify = [int](New-DirectoryRule $sid 'Modify').FileSystemRights
            $read = [int]$rule.FileSystemRights
            $permission = if (($rights -band $modify) -eq $modify) { 'modify' }
                elseif (($rights -band $read) -eq $read) { 'read' } else { 'custom' }
            $rows[$drive.Name] = @{ path = $drive.Name; permission = $permission; source = 'external'; removable = (-not $historyError -and $external.Count -eq 1); rights = $rights; sid = $sid }
        } catch {
            $unreadableDrives += $drive.Name
        }
    }
    @{ directories = @($rows.Values | Sort-Object -Property { $_.path }); historyError = $historyError; unreadableDrives = $unreadableDrives }
}

function Remove-ExternalDriveRule($Request, $User) {
    $sid = [string]$User.SID
    $path = [string]$Request.path
    if ($Request.account -ne $User.Name -or $Request.sid -ne $sid) { throw 'The remote account changed. Refresh and try again.' }
    $drive = [IO.DriveInfo]::GetDrives() | Where-Object { $_.Name -eq $path -and $_.DriveType -eq 'Fixed' -and $_.IsReady }
    if (-not $drive) { throw 'The selected fixed drive is unavailable.' }
    if (@(Get-DirectoryGrants $sid | Where-Object path -eq $path).Count) { throw 'Use Revoke Selected for WBSM grants.' }
    $acl = Get-Acl -LiteralPath $drive.Name
    $rules = @(Find-DirectoryRule $acl (New-DirectoryRule $sid 'ReadAndExecute'))
    if ($rules.Count -ne 1 -or [int]$rules[0].FileSystemRights -ne $Request.rights) {
        throw 'The external rule changed after it was displayed. Refresh and try again.'
    }
    $acl.RemoveAccessRuleSpecific($rules[0])
    Set-Acl -LiteralPath $drive.Name -AclObject $acl
    Get-DeploymentDirectoryList $Request $User
}

function Set-DeploymentDirectoryGrant($Request, $User) {
    if ($Request.account -ne $User.Name) { throw 'The remote account changed. Refresh and try again.' }
    $permission = [string]$Request.permission
    $revoke = $Request.action -eq 'revoke-directory'
    if (-not $revoke -and $permission -cnotin 'read', 'modify') { throw 'Choose read-only or modify access.' }
    $path = [string]$Request.path
    if ($path -notmatch '^[A-Za-z]:[\\/]') { throw 'Choose a local folder or drive.' }
    $directory = Get-Item -LiteralPath $path -Force
    if (-not $directory.PSIsContainer) { throw 'Choose an existing folder or drive.' }
    for ($parent = $directory; $parent; $parent = $parent.Parent) {
        if ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'Choose a directory outside junctions and symbolic links.'
        }
    }
    $path = $directory.FullName
    $sid = [string]$User.SID
    $json = (Get-ItemProperty -LiteralPath $registry -Name ConnectionInfo).ConnectionInfo
    $info = @{}
    $savedInfo = Read-WbsmJson $json 'ConnectionInfo'
    foreach ($property in $savedInfo.PSObject.Properties) { $info[$property.Name] = $property.Value }
    if (-not $info.enabled -or $info.account -ne $User.Name) { throw 'Refresh remote access before granting directory permissions.' }
    $grants = @(Get-DirectoryGrants $sid)
    $previous = $grants | Where-Object path -eq $path | Select-Object -First 1
    $acl = Get-Acl -LiteralPath $path
    $original = Get-Acl -LiteralPath $path
    if ($revoke -and -not $previous) { throw 'This directory grant is no longer managed by WBSM.' }
    if ($previous) { Remove-OwnedDirectoryRules $acl $sid $previous }
    $updated = @($grants | Where-Object path -ne $path)
    $applied = $null
    if (-not $revoke) {
        $requested = New-DirectoryRule $sid (Get-DirectoryRights $permission)
        $existing = @(Find-DirectoryRule $acl $requested)
        if ($existing.Count -gt 1) { throw 'Multiple overlapping rules must be reviewed in Windows Security before granting access.' }
        $baseline = if ($existing.Count) { [int]$existing[0].FileSystemRights }
        $required = [int]$requested.FileSystemRights
        if ($existing.Count -and -not $previous -and ($baseline -band $required) -eq $required) {
            return @{ directoryGrantConflict = @{ path = $path; account = $User.Name; covered = $true } }
        }
        $applied = New-DirectoryRule $sid ($baseline -bor $required)
        if ($existing.Count) { $acl.RemoveAccessRuleSpecific($existing[0]) }
        $acl.AddAccessRule($applied)
        $updated += @{ path = $path; permission = $permission; sid = $sid;
            originalRights = $baseline; appliedRights = [int]$applied.FileSystemRights }
    }
    $info.directories = @($updated | Select-Object path, permission)
    Set-Acl -LiteralPath $path -AclObject $acl
    try {
        if ($applied) {
            $persisted = Get-Acl -LiteralPath $path
            $matches = @(Find-DirectoryRule $persisted $applied)
            if ($matches.Count -ne 1 -or $matches[0].FileSystemRights -ne $applied.FileSystemRights) {
                throw 'Windows did not preserve the expected directory rule. The original ACL will be restored.'
            }
        }
        Save-ConnectionInfo $info
        New-ItemProperty -LiteralPath $registry -Name DirectoryGrants -PropertyType String -Force `
            -Value (ConvertTo-Json -InputObject @{ grants = @($updated) } -Depth 5 -Compress) | Out-Null
    } catch {
        Set-Acl -LiteralPath $path -AclObject $original
        $old = @{}
        foreach ($property in $savedInfo.PSObject.Properties) { $old[$property.Name] = $property.Value }
        Save-ConnectionInfo $old
        throw
    }
    $info
}

function Remove-DirectoryGrants([string]$Sid) {
    foreach ($grant in @(Get-DirectoryGrants $Sid)) {
        if (-not (Test-Path -LiteralPath $grant.path -PathType Container)) { continue }
        $directory = Get-Item -LiteralPath $grant.path -Force
        for ($parent = $directory; $parent; $parent = $parent.Parent) {
            if ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw "Cannot safely remove directory permissions through a link: $($grant.path)"
            }
        }
        $acl = Get-Acl -LiteralPath $grant.path
        Remove-OwnedDirectoryRules $acl $Sid $grant
        Set-Acl -LiteralPath $grant.path -AclObject $acl
    }
}

function Get-MsiProductCode([string]$Installer) {
    $msi = New-Object -ComObject WindowsInstaller.Installer
    $flags = [Reflection.BindingFlags]::InvokeMethod
    $db = $msi.GetType().InvokeMember('OpenDatabase', $flags, $null, $msi, @($Installer, 0))
    $view = $db.GetType().InvokeMember('OpenView', $flags, $null, $db,
        @('SELECT `Value` FROM `Property` WHERE `Property` = ''ProductCode'''))
    $null = $view.GetType().InvokeMember('Execute', $flags, $null, $view, $null)
    $row = $view.GetType().InvokeMember('Fetch', $flags, $null, $view, $null)
    $code = $row.GetType().InvokeMember('StringData', [Reflection.BindingFlags]::GetProperty, $null, $row, @(1))
    if ($code -notmatch '^\{[0-9a-fA-F-]{36}\}$') { throw 'Could not identify the OpenSSH MSI product.' }
    return $code
}

function Get-OwnedOpenSsh([string]$Sshd) {
    $recorded = (Get-ItemProperty -LiteralPath $registry -Name OpenSshOwnership -ErrorAction SilentlyContinue).OpenSshOwnership
    if (-not $recorded -or -not $Sshd -or -not (Test-Path -LiteralPath $Sshd -PathType Leaf)) { return }
    $owner = Read-WbsmJson $recorded 'OpenSshOwnership'
    if ($owner.productCode -notmatch '^\{[0-9a-fA-F-]{36}\}$' -or $owner.servicePath -ine $Sshd) { return }
    $uninstallKey = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\' + $owner.productCode
    if ((Test-Path -LiteralPath $uninstallKey) -and (Get-FileHash -LiteralPath $Sshd).Hash -eq $owner.sha256) {
        return $owner
    }
}

function Get-OpenSshRemoval([string]$Sshd, [string]$BundledInstaller) {
    $capability = 'OpenSSH.Server~~~~0.0.1.0'
    $systemSshd = Join-Path $systemDirectory 'OpenSSH\sshd.exe'
    if ($Sshd -ieq $systemSshd) {
        $feature = Get-WindowsCapability -Online -Name $capability
        if ($feature.State -eq 'Installed') { return @{ capability = $capability } }
    }
    $owner = Get-OwnedOpenSsh $Sshd
    if ($owner) { return @{ productCode = $owner.productCode } }
    $msiSshd = Join-Path $env:ProgramFiles 'OpenSSH\sshd.exe'
    if ($Sshd -ieq $msiSshd -and $BundledInstaller -and (Test-Path -LiteralPath $BundledInstaller -PathType Leaf)) {
        $binarySignature = Get-AuthenticodeSignature -LiteralPath $Sshd
        $installerSignature = Get-AuthenticodeSignature -LiteralPath $BundledInstaller
        if ($binarySignature.Status -eq 'Valid' -and $installerSignature.Status -eq 'Valid' -and
            $binarySignature.SignerCertificate.Subject -match '(^|, )CN=Microsoft Corporation(,|$)' -and
            $installerSignature.SignerCertificate.Subject -match '(^|, )CN=Microsoft Corporation(,|$)') {
            $productCode = Get-MsiProductCode $BundledInstaller
            $product = Get-ItemProperty -LiteralPath ('HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\' + $productCode) -ErrorAction SilentlyContinue
            if ($product.WindowsInstaller -eq 1 -and $product.DisplayName -match 'OpenSSH') {
                return @{ productCode = $productCode }
            }
        }
    }
    if ($Sshd) { throw 'Cannot identify this OpenSSH installation. Nothing was removed.' }
    return @{}
}

function Remove-ManagedAccess($Entry, [string]$Sshd) {
    $config = Join-Path $sshData 'sshd_config'
    if (Test-Path -LiteralPath $config) {
        $original = [IO.File]::ReadAllBytes($config)
        $settings = [IO.File]::ReadAllText($config)
        $matchesFound = [regex]::Matches($settings, $managedBlock)
        if ($matchesFound.Count -gt 1 -or ($settings.Contains($marker) -and $matchesFound.Count -ne 1)) {
            throw 'The WBSM SSH block could not be identified safely.'
        }
        if ($matchesFound.Count) {
            if ($Entry) { Set-AccountDisabled $Entry $true }
            try {
                [IO.File]::WriteAllText($config, [regex]::Replace($settings, $managedBlock, ''))
                if ($Sshd) {
                    Invoke-Checked $Sshd @('-t', '-f', $config) | Out-Null
                    if ((Get-Service sshd).Status -eq 'Running') { Restart-Service sshd }
                }
            } catch {
                [IO.File]::WriteAllBytes($config, $original)
                if ((Get-Service sshd -ErrorAction SilentlyContinue).Status -eq 'Running') { Restart-Service sshd }
                throw
            }
        }
    }
    if ($Entry) { Set-AccountDisabled $Entry $true }
    foreach ($ruleName in 'WBSM-OpenSSH-In-TCP', 'WBSM-OpenSSH-Managed-Port-In-TCP') {
        Get-NetFirewallRule -Name $ruleName -ErrorAction SilentlyContinue |
            Where-Object Description -eq $firewallDescription | Remove-NetFirewallRule
    }
    $keyFile = Join-Path $sshData 'wbsm-deploy_authorized_keys'
    if ($Entry -and (Test-Path -LiteralPath $keyFile -PathType Leaf)) { Remove-Item -LiteralPath $keyFile }
    Save-ConnectionInfo @{ enabled = $false }
}

function Set-AccountDisabled([System.DirectoryServices.DirectoryEntry]$Entry, [bool]$Disabled) {
    $Entry.InvokeSet('AccountDisabled', @($Disabled))
    $Entry.CommitChanges()
}

function Set-WbsmStartup([bool]$StartWithApp) {
    Set-Service sshd -StartupType Manual
    $serviceRegistry = 'HKLM:\SYSTEM\CurrentControlSet\Services\sshd'
    New-ItemProperty -LiteralPath $serviceRegistry -Name WbsmStartWithApp -PropertyType DWord -Value ([int]$StartWithApp) -Force | Out-Null
}

function New-RandomBytes([int]$Count) {
    $bytes = New-Object byte[] $Count
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return ,$bytes
}

function Find-Account([string]$Name) {
    Get-CimInstance Win32_UserAccount -Filter "LocalAccount=TRUE AND Name='$Name'"
}

function New-AccountName {
    for ($attempt = 0; $attempt -lt 32; $attempt++) {
        $name = 'wbsm-' + [BitConverter]::ToString((New-RandomBytes 2)).Replace('-', '').ToLowerInvariant()
        if (-not (Find-Account $name)) { return $name }
    }
    throw 'Could not allocate an unused account name.'
}

function Get-DeploymentKeyRows([string[]]$Lines) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        for ($i = 0; $i -lt $Lines.Count; $i++) {
            if ($Lines[$i] -notmatch '^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521))[ \t]+([A-Za-z0-9+/]+={0,2})(?:[ \t]+(.*))?$') { continue }
            try { $blob = [Convert]::FromBase64String($Matches[2]) } catch { continue }
            $fingerprint = 'SHA256:' + [Convert]::ToBase64String($hash.ComputeHash($blob)).TrimEnd('=')
            @{ index = $i; fingerprint = $fingerprint; comment = [string]$Matches[3]; publicKey = $Lines[$i] }
        }
    } finally { $hash.Dispose() }
}

function Enter-DeploymentKeyWriteLock {
    $lockPath = Join-Path $sshData 'wbsm-key-write.lock'
    for ($attempt = 0; $attempt -lt 40; $attempt++) {
        try { return [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None') }
        catch [IO.IOException] {
            if ($attempt -eq 39) { throw 'The WBSM public key file is busy. Retry shortly.' }
            Start-Sleep -Milliseconds 100
        }
    }
}

function Write-DeploymentKeyLines([string]$Path, [string[]]$Lines, [switch]$ChangeEnrollment) {
    $staged = "$Path.$([Guid]::NewGuid().ToString('N')).tmp"
    $backup = "$staged.bak"
    try {
        [IO.File]::WriteAllLines($staged, $Lines)
        if ($ChangeEnrollment) {
            # All SSH keys share a Windows SID. Invalidate existing desktop grants in every
            # WBSM instance before replacing the key file, including imports from the API.
            if (!(Test-Path -LiteralPath $registry)) { New-Item -Path $registry -Force | Out-Null }
            New-ItemProperty -LiteralPath $registry -Name DesktopGrantRevision -PropertyType String -Force `
                -Value ([Guid]::NewGuid().ToString('N')) | Out-Null
        }
        [IO.File]::Replace($staged, $Path, $backup)
    } finally {
        Remove-Item -LiteralPath $staged, $backup -ErrorAction SilentlyContinue
    }
}

function Manage-DeploymentKeys($Request) {
    if ($Request.action -notin 'key-revoke', 'key-revoke-all') {
        return Update-DeploymentKeys $Request
    }
    $lock = Enter-DeploymentKeyWriteLock
    try { Update-DeploymentKeys $Request } finally { $lock.Dispose() }
}

function Update-DeploymentKeys($Request) {
    if ($Request.account -ne $account) { throw 'The remote account changed. Refresh and try again.' }
    $file = Join-Path $sshData 'wbsm-deploy_authorized_keys'
    $lines = @(if (Test-Path -LiteralPath $file -PathType Leaf) { [IO.File]::ReadAllLines($file) })
    $rows = @(Get-DeploymentKeyRows $lines)
    if ($Request.action -in 'key-revoke', 'key-revoke-all') {
        $selected = if ($Request.action -eq 'key-revoke-all') { $rows } else {
            @($rows | Where-Object { $_.fingerprint -ceq $Request.fingerprint })
        }
        $selected = @($selected | Where-Object { $_ })
        if (-not $selected.Count) { throw 'This public key is no longer authorized.' }
        $indices = @($selected | ForEach-Object { $_.index })
        $remaining = @(for ($i = 0; $i -lt $lines.Count; $i++) {
            if ($i -notin $indices) { $lines[$i] }
        })
        if ($Request.keepOne -eq $true -and @(Get-DeploymentKeyRows $remaining).Count -eq 0) {
            throw 'Cannot remotely remove the last SSH public key. Enroll and test a replacement first.'
        }
        Write-DeploymentKeyLines $file ([string[]]$remaining) -ChangeEnrollment
        $rows = @(Get-DeploymentKeyRows $remaining)
    }
    @{
        keys = @($rows | Group-Object -Property { $_.fingerprint } -CaseSensitive | ForEach-Object {
            @{ fingerprint = $_.Name; comment = $_.Group[0].comment; publicKey = $_.Group[0].publicKey }
        })
    }
}

function Import-DeploymentKey([string]$PublicKey, $Sid, [string]$Keygen) {
    if ($PublicKey -notmatch '^(ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp(?:256|384|521)) [A-Za-z0-9+/]+={0,2}(?: [^\r\n]+)?$') {
        throw 'Choose a single OpenSSH public key (.pub).'
    }
    $temporaryKey = [IO.Path]::GetTempFileName()
    try {
        [IO.File]::WriteAllText($temporaryKey, $PublicKey + [Environment]::NewLine)
        $fingerprint = Invoke-Checked $Keygen @('-lf', $temporaryKey)
    } finally {
        Remove-Item -LiteralPath $temporaryKey -ErrorAction SilentlyContinue
    }
    $lock = Enter-DeploymentKeyWriteLock
    try { Add-DeploymentKey $PublicKey $Sid $fingerprint } finally { $lock.Dispose() }
}

function Ensure-DeploymentKeyFile($Sid) {
    $file = Join-Path $sshData 'wbsm-deploy_authorized_keys'
    if (-not (Test-Path -LiteralPath $file)) {
        New-Item -Path $file -ItemType File | Out-Null
        try {
            $icacls = Join-Path $systemDirectory 'icacls.exe'
            Invoke-Checked $icacls @($file, '/inheritance:r', '/grant:r', '*S-1-5-18:F',
                '*S-1-5-32-544:F', "*${Sid}:R") | Out-Null
            Invoke-Checked $icacls @($file, '/setowner', '*S-1-5-32-544') | Out-Null
        } catch {
            Remove-Item -LiteralPath $file -ErrorAction SilentlyContinue
            throw
        }
    }
    return $file
}

function Add-DeploymentKey([string]$PublicKey, $Sid, [string]$Fingerprint) {
    $file = Ensure-DeploymentKeyFile $Sid
    if ($fingerprint -cnotmatch '(SHA256:[A-Za-z0-9+/]+)') {
        throw 'Could not determine the SSH public key fingerprint.'
    }
    $keyFingerprint = $Matches[1]
    $lines = [IO.File]::ReadAllLines($file)
    $rows = @(Get-DeploymentKeyRows $lines)
    if ($keyFingerprint -cnotin $rows.fingerprint) {
        Write-DeploymentKeyLines $file ($lines + $PublicKey) -ChangeEnrollment
    }
    return $fingerprint
}

function Rename-Account([string]$OldName, [string]$NewName) {
    if (-not ('WbsmAccountRename' -as [type])) {
        Add-Type -TypeDefinition @'
using System.Runtime.InteropServices;
public static class WbsmAccountRename {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct UserInfo {
        [MarshalAs(UnmanagedType.LPWStr)] public string Name;
    }
    [DllImport("Netapi32.dll", CharSet = CharSet.Unicode, ExactSpelling = true)]
    private static extern int NetUserSetInfo(string server, string user, int level, ref UserInfo info, out int parameter);
    public static int Rename(string oldName, string newName) {
        UserInfo info = new UserInfo { Name = newName };
        int parameter;
        return NetUserSetInfo(null, oldName, 0, ref info, out parameter);
    }
}
'@
    }
    $status = [WbsmAccountRename]::Rename($OldName, $NewName)
    if ($status) { throw "Windows could not rename the account (status $status)." }
}

function Invoke-WbsmBrowserProbe($Request, $User) {
    $runtime = [IO.Path]::GetFullPath([string]$Request.runtime)
    if ($runtime -notmatch '(?i)\\WindowsBatchScriptManager\\Browser\\runtime-[a-z0-9_]+$' -or
        $Request.node -notmatch '^node/node-v[0-9.]+-win-x64/node\.exe$') {
        throw 'Invalid WBSM browser runtime path.'
    }
    $node = Join-Path $runtime $Request.node
    $probe = Join-Path $runtime 'browser_probe.cjs'
    $browser = [IO.Path]::GetFullPath([string]$Request.browser)
    foreach ($file in $node, $probe, $browser) {
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { throw 'The browser verification files are missing.' }
    }

    $saved = Read-WbsmJson (Get-ItemProperty -LiteralPath $registry -Name ConnectionInfo).ConnectionInfo 'ConnectionInfo'
    if (-not $saved.enabled -or $saved.account -ne $User.Name -or $saved.ports.Count -ne 1) {
        throw 'Refresh the WBSM remote connection before verifying the browser.'
    }
    $port = [int]$saved.ports[0]
    if ($port -lt 1 -or $port -gt 65535) { throw 'The SSH port is invalid.' }
    $service = Get-CimInstance Win32_Service -Filter "Name='sshd'"
    if ($service.State -ne 'Running' -or $service.PathName -notmatch '^\s*"?(.+?sshd\.exe)"?\s*$') {
        throw 'Start the configured OpenSSH service before verifying the browser.'
    }
    $bin = Split-Path $Matches[1]
    $keygen = Join-Path $bin 'ssh-keygen.exe'
    $ssh = Join-Path $PSScriptRoot 'openssh-client\ssh.exe'
    if (-not (Test-Path -LiteralPath $ssh -PathType Leaf)) {
        $ssh = Join-Path $bin 'ssh.exe'
    }
    if (-not (Test-Path -LiteralPath $ssh -PathType Leaf)) {
        $ssh = Join-Path $systemDirectory 'OpenSSH\ssh.exe'
    }
    if (-not (Test-Path -LiteralPath $ssh -PathType Leaf)) {
        throw 'An OpenSSH Client is unavailable for local verification. Use the WBSM offline build with its bundled client.'
    }
    $hostKey = Join-Path $sshData 'ssh_host_ed25519_key.pub'
    if (-not (Test-Path -LiteralPath $hostKey -PathType Leaf)) {
        throw 'The local OpenSSH Ed25519 host key is unavailable.'
    }
    $hostPublic = [IO.File]::ReadAllText($hostKey).Trim()
    if ($hostPublic -notmatch '^(ssh-ed25519 [A-Za-z0-9+/]+={0,2})(?: [^\r\n]*)?$') {
        throw 'The local OpenSSH host key is invalid.'
    }
    $pinnedHost = $Matches[1]
    $temp = Split-Path $RequestPath
    $key = Join-Path $temp 'browser-verification-key'
    $hosts = Join-Path $temp 'known_hosts'
    $hostName = if ($port -eq 22) { '127.0.0.1' } else { "[127.0.0.1]:$port" }
    [IO.File]::WriteAllText($hosts, "$hostName $pinnedHost" + [Environment]::NewLine)
    $line = $null
    $keyFile = $null
    try {
        $generated = Start-Process -FilePath $keygen -ArgumentList ('-q -t ed25519 -N "" -f "{0}"' -f $key) -WindowStyle Hidden -Wait -PassThru
        if ($generated.ExitCode -ne 0) { throw 'Could not create a temporary browser verification key.' }
        $publicKey = [IO.File]::ReadAllText("$key.pub").Trim()
        if ($publicKey -notmatch '^(ssh-ed25519 [A-Za-z0-9+/]+={0,2})(?: [^\r\n]*)?$') {
            throw 'The temporary verification key is invalid.'
        }
        $publicKey = $Matches[1]
        $quoted = @($node, $probe, $runtime, $browser | ForEach-Object { "'" + $_.Replace("'", "''") + "'" })
        $script = '& ' + $quoted[0] + ' --preserve-symlinks --preserve-symlinks-main ' +
            (($quoted | Select-Object -Skip 1) -join ' ') + '; exit $LASTEXITCODE'
        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script))
        $expires = [DateTime]::UtcNow.AddMinutes(3).ToString("yyyyMMddHHmmss'Z'")
        $line = 'restrict,from="127.0.0.1",expiry-time="{0}",command="powershell.exe -NoProfile -NonInteractive -EncodedCommand {1}" {2} wbsm-browser-verification' -f $expires, $encoded, $publicKey
        $lock = Enter-DeploymentKeyWriteLock
        try {
            $keyFile = Ensure-DeploymentKeyFile $User.SID
            Write-DeploymentKeyLines $keyFile (@([IO.File]::ReadAllLines($keyFile)) + $line)
        } finally { $lock.Dispose() }
        $arguments = '-4 -n -T -F none -p {0} -l {1} -i "{2}" -o BatchMode=yes -o IdentitiesOnly=yes -o PreferredAuthentications=publickey -o ConnectTimeout=8 -o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519 -o "UserKnownHostsFile={3}" 127.0.0.1 wbsm-browser-verification' -f $port, $User.Name, $key, $hosts
        $start = New-Object Diagnostics.ProcessStartInfo
        $start.FileName = $ssh
        $start.Arguments = $arguments
        $start.UseShellExecute = $false
        $start.CreateNoWindow = $true
        $start.RedirectStandardError = $true
        $child = [Diagnostics.Process]::Start($start)
        try {
            $errors = $child.StandardError.ReadToEndAsync()
            if (-not $child.WaitForExit(65000)) {
                $child.Kill()
                throw 'The browser verification command timed out over local SSH.'
            }
            $detail = $errors.GetAwaiter().GetResult().Trim()
            if ($child.ExitCode -notin 0, 1) {
                throw "Local SSH browser verification failed ($($child.ExitCode)). $detail"
            }
            return @{ exitCode = $child.ExitCode; detail = $detail }
        } finally {
            $child.Dispose()
        }
    } finally {
        if ($keyFile -and $line) {
            $lock = Enter-DeploymentKeyWriteLock
            try {
                if (Test-Path -LiteralPath $keyFile -PathType Leaf) {
                    Write-DeploymentKeyLines $keyFile @([IO.File]::ReadAllLines($keyFile) | Where-Object { $_ -cne $line })
                }
            } finally { $lock.Dispose() }
        }
    }
}

try {
    $request = Read-WbsmJson (Get-Content -LiteralPath $RequestPath -Raw -Encoding UTF8) 'remote access request'
    if ($request.expectedSid) {
        $who = New-Object Security.Principal.NTAccount($env:COMPUTERNAME, [string]$request.account)
        $currentSid = $who.Translate([Security.Principal.SecurityIdentifier]).Value
        $active = Read-WbsmJson (Get-ItemProperty -LiteralPath $registry -Name ConnectionInfo).ConnectionInfo 'ConnectionInfo'
        if ($currentSid -ne $request.expectedSid -or !$active.enabled -or $active.account -ne $request.account) {
            throw 'Remote enrollment changed. Refresh the management policy.'
        }
    }
    if ($request.action -in 'ssh-audit', 'sftp-audit') {
        if ($request.action -eq 'sftp-audit') {
            if ($request.enabled -isnot [bool]) { throw 'An SFTP logging setting is required.' }
            Set-SftpAudit $request.enabled
        }
        Write-Result (Get-SshAudit)
        exit 0
    }
    if ($request.action -eq 'port') {
        Write-Result (Set-SharedPort $request)
        exit 0
    }
    if ($request.action -eq 'service-startup') {
        if ($request.startWithApp -isnot [bool]) { throw 'A startup setting is required.' }
        Set-WbsmStartup $request.startWithApp
        Write-Result @{ startWithApp = $request.startWithApp }
        exit 0
    }
    if ($request.action -in 'service-start', 'service-stop', 'service-restart') {
        $service = Get-Service -Name sshd -ErrorAction SilentlyContinue
        if (-not $service) { throw 'OpenSSH Server is not installed. Enable remote access first.' }
        $targetStatus = 'Running'
        switch ($request.action) {
            'service-start' { Start-Service -InputObject $service }
            'service-stop' {
                Stop-Service -InputObject $service
                $targetStatus = 'Stopped'
            }
            'service-restart' { Restart-Service -InputObject $service }
        }
        $service.WaitForStatus($targetStatus, [TimeSpan]::FromSeconds(20))
        Write-Result @{ serviceStatus = $targetStatus }
        exit 0
    }
    if ((Get-CimInstance Win32_ComputerSystem).DomainRole -ge 4) {
        throw 'This setup requires a local Windows account and cannot run on a domain controller.'
    }
    $managed = @(Get-CimInstance Win32_UserAccount -Filter "LocalAccount=TRUE AND Description='$description'")
    if ($managed.Count -gt 1) { throw 'More than one managed deployment account exists.' }
    $user = $managed | Select-Object -First 1
    if ($user) { $account = $user.Name }
    if ($request.action -eq 'forwarding') {
        if (!$user) { throw 'Enable remote access first.' }
        Write-Result (Set-WbsmForwarding $request $account)
        exit 0
    }
    if ($request.action -eq 'browser-probe') {
        if (-not $user -or $user.Disabled -or $request.account -ne $account) { throw 'Enable or refresh the WBSM remote account first.' }
        Write-Result (Invoke-WbsmBrowserProbe $request $user)
        exit 0
    }
    if ($request.action -notin 'enable', 'password', 'rename', 'disable', 'key', 'key-list', 'key-list-for-copy', 'key-revoke', 'key-revoke-all', 'list-directories', 'remove-external-drive-rule', 'grant-directories', 'grant-directory', 'revoke-directory', 'revoke-all-directories', 'uninstall-ssh') { throw 'Unknown enrollment action.' }
    if ($request.action -in 'password', 'rename', 'key', 'key-list', 'key-list-for-copy', 'key-revoke', 'key-revoke-all', 'list-directories', 'remove-external-drive-rule', 'grant-directories', 'grant-directory', 'revoke-directory', 'revoke-all-directories' -and (-not $user -or $user.Disabled)) {
        throw 'Enable remote access first.'
    }
    if ($request.action -eq 'key') {
        $stored = (Get-ItemProperty -LiteralPath $registry -Name ConnectionInfo).ConnectionInfo
        $saved = Read-WbsmJson $stored 'ConnectionInfo'
        if (-not $saved.enabled -or $saved.account -ne $account -or
            ($request.account -and $request.account -ne $account)) {
            throw 'The remote account changed. Refresh and try again.'
        }
        $service = Get-CimInstance Win32_Service -Filter "Name='sshd'"
        if (-not $service -or $service.PathName -notmatch '^\s*"?(.+?sshd\.exe)"?\s*$') {
            throw 'Cannot identify the configured OpenSSH service.'
        }
        $sshd = [Environment]::ExpandEnvironmentVariables($Matches[1])
        $keygen = Join-Path (Split-Path $sshd) 'ssh-keygen.exe'
        $result = @{}
        foreach ($property in $saved.PSObject.Properties) {
            if ($property.Name -ne 'password') { $result[$property.Name] = $property.Value }
        }
        $result.importedKeyFingerprint = Import-DeploymentKey $request.publicKey ([string]$user.SID) $keygen
        Write-Result $result
        exit 0
    }
    if ($request.action -eq 'key-list-for-copy') {
        $listed = Manage-DeploymentKeys $request
        Write-Result @{ keys = @($listed.keys | Select-Object -Property @{ Name = 'fingerprint'; Expression = { $_.fingerprint } }, @{ Name = 'comment'; Expression = { $_.comment } }) }
        exit 0
    }
    if ($request.action -in 'key-list', 'key-revoke', 'key-revoke-all') {
        Write-Result (Manage-DeploymentKeys $request)
        exit 0
    }
    if ($request.action -eq 'remove-external-drive-rule') {
        Write-Result (Remove-ExternalDriveRule $request $user)
        exit 0
    }
    if ($request.action -eq 'list-directories') {
        try { $directoryList = Get-DeploymentDirectoryList $request $user }
        catch { throw "Could not read directory ACLs: $($_.Exception.Message)" }
        Write-Result $directoryList
        exit 0
    }
    if ($request.action -eq 'revoke-all-directories') {
        if ($request.account -ne $account) { throw 'The remote account changed. Refresh and try again.' }
        $failures = @()
        foreach ($grant in @(Get-DirectoryGrants ([string]$user.SID))) {
            try {
                Set-DeploymentDirectoryGrant @{ action = 'revoke-directory'; path = $grant.path; account = $account } $user | Out-Null
            } catch {
                $failures += "$($grant.path): $($_.Exception.Message)"
            }
        }
        $json = (Get-ItemProperty -LiteralPath $registry -Name ConnectionInfo).ConnectionInfo
        $info = @{}
        foreach ($property in (Read-WbsmJson $json 'ConnectionInfo').PSObject.Properties) { $info[$property.Name] = $property.Value }
        if ($failures.Count) { $info.error = 'Some directory grants could not be revoked: ' + ($failures -join '; ') }
        Write-Result $info
        exit 0
    }
    if ($request.action -eq 'grant-directories') {
        if ($request.account -ne $account) { throw 'The remote account changed. Refresh and try again.' }
        $paths = @($request.paths)
        if ($paths.Count -lt 1 -or $paths.Count -gt 100) { throw 'Select between 1 and 100 directories.' }
        $outcomes = @()
        foreach ($path in $paths) {
            try {
                $result = Set-DeploymentDirectoryGrant @{
                    action = 'grant-directory'; path = $path; account = $account; permission = $request.permission
                } $user
                $status = if ($result.directoryGrantConflict) { 'existing_rule' } else { 'granted' }
                $outcomes += @{ path = $path; status = $status }
            } catch {
                $outcomes += @{ path = $path; status = 'failed'; error = $_.Exception.Message }
            }
        }
        $json = (Get-ItemProperty -LiteralPath $registry -Name ConnectionInfo).ConnectionInfo
        $info = @{}
        foreach ($property in (Read-WbsmJson $json 'ConnectionInfo').PSObject.Properties) { $info[$property.Name] = $property.Value }
        $info.grantResults = $outcomes
        Write-Result $info
        exit 0
    }
    if ($request.action -in 'grant-directory', 'revoke-directory') {
        Write-Result (Set-DeploymentDirectoryGrant $request $user)
        exit 0
    }
    $previousName = $account
    if (-not $user -and $request.action -eq 'enable') { $account = New-AccountName }
    if ($request.action -eq 'rename') {
        $account = if ($request.name) { ([string]$request.name).ToLowerInvariant() } else { New-AccountName }
        if ($account -cnotmatch '^[a-z][a-z0-9-]{0,19}$') {
            throw 'Use 1 to 20 letters, digits or hyphens, starting with a letter.'
        }
        if ($account -ne $previousName -and (Find-Account $account)) { throw 'This Windows account name is already in use.' }
    }
    $entry = if ($user) {
        New-Object System.DirectoryServices.DirectoryEntry -ArgumentList "WinNT://$env:COMPUTERNAME/$previousName,user"
    }
    if ($request.action -eq 'disable') {
        if ($entry) { Set-AccountDisabled $entry $true }
        Save-ConnectionInfo @{ enabled = $false; account = $account }
        Write-Result @{ enabled = $false; account = $account; message = 'New logins are disabled. Close any existing SSH sessions separately.' }
        exit 0
    }
    if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { throw 'This release supports Windows x64.' }

    $service = Get-CimInstance Win32_Service -Filter "Name='sshd'"
    if ($request.action -eq 'uninstall-ssh') {
        $sshd = if ($service -and $service.PathName -match '^\s*"?(.+?sshd\.exe)"?\s*$') {
            [Environment]::ExpandEnvironmentVariables($Matches[1])
        }
        if ($service -and -not $sshd) { throw 'Cannot identify this OpenSSH service. Nothing was removed.' }
        $removal = Get-OpenSshRemoval $sshd $request.installer
        Remove-ManagedAccess $entry $sshd
        if ($user) { Remove-DirectoryGrants ([string]$user.SID) }
        $restartRequired = $false
        if ($removal.productCode) {
            $options = '/x {0} /qn /norestart' -f $removal.productCode
            $uninstall = Start-Process (Join-Path $systemDirectory 'msiexec.exe') -ArgumentList $options -Wait -PassThru
            if ($uninstall.ExitCode -notin 0, 3010) { throw "OpenSSH uninstall failed ($($uninstall.ExitCode)). WBSM access was removed." }
            $restartRequired = $uninstall.ExitCode -eq 3010
        } elseif ($removal.capability) {
            $feature = Remove-WindowsCapability -Online -Name $removal.capability
            $restartRequired = $feature.RestartNeeded -eq $true -or $feature.RestartNeeded -eq 'Yes'
        }
        if (-not $restartRequired -and (Get-Service sshd -ErrorAction SilentlyContinue)) {
            throw 'The OpenSSH service still exists. Removal did not complete.'
        }
        if ($entry) {
            $computer = New-Object System.DirectoryServices.DirectoryEntry -ArgumentList "WinNT://$env:COMPUTERNAME,computer"
            $computer.Children.Remove($entry)
        }
        $backup = Join-Path $sshData 'wbsm-forwarding.bak'
        if (Test-Path -LiteralPath $backup -PathType Leaf) { Remove-Item -LiteralPath $backup -Force }
        Remove-ItemProperty -LiteralPath $registry -Name OpenSshOwnership,ConnectionInfo,DirectoryGrants,Forwarding,DesktopGrantRevision -ErrorAction SilentlyContinue
        Write-Result @{ enabled = $false; restartRequired = $restartRequired }
        exit 0
    }
    $installed = -not $service
    $existingFirewallRule = Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue
    if (-not $service) {
        if (-not $request.installer -or -not (Test-Path -LiteralPath $request.installer -PathType Leaf)) {
            throw 'This build has no offline OpenSSH MSI. Use the offline edition.'
        }
        $signature = Get-AuthenticodeSignature -LiteralPath $request.installer
        if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch '(^|, )CN=Microsoft Corporation(,|$)') {
            throw 'The OpenSSH MSI does not have a valid Microsoft signature.'
        }
        $productCode = Get-MsiProductCode $request.installer
        $installerArguments = '/i "{0}" ADDLOCAL=Server /qn /norestart' -f $request.installer
        $install = Start-Process -FilePath (Join-Path $systemDirectory 'msiexec.exe') -ArgumentList $installerArguments -Wait -PassThru
        if ($install.ExitCode -eq 3010) { throw 'Restart Windows to finish OpenSSH installation, then enable remote access again.' }
        if ($install.ExitCode -ne 0) { throw "OpenSSH installation failed: $($install.ExitCode)" }
        $service = Get-CimInstance Win32_Service -Filter "Name='sshd'"
    }
    if (-not $service -or $service.PathName -notmatch '^\s*"?(.+?sshd\.exe)"?\s*$') {
        throw 'OpenSSH uses a custom service command. Configure this installation manually.'
    }
    $sshd = [Environment]::ExpandEnvironmentVariables($Matches[1])
    if ($installed) {
        $ownership = @{ productCode = $productCode; servicePath = $sshd; sha256 = (Get-FileHash -LiteralPath $sshd).Hash }
        New-Item -Path $registry -Force | Out-Null
        New-ItemProperty -LiteralPath $registry -Name OpenSshOwnership -PropertyType String -Force `
            -Value ($ownership | ConvertTo-Json -Compress) | Out-Null
    }
    Start-Service sshd
    $config = Join-Path $sshData 'sshd_config'
    $record = Join-Path $sshData 'wbsm-deploy.json'
    $original = [IO.File]::ReadAllBytes($config)
    $settings = [IO.File]::ReadAllText($config)
    $grants = if ($user -and (Test-Path -LiteralPath $record)) {
        Read-WbsmJson (Get-Content -LiteralPath $record -Raw -Encoding UTF8) 'wbsm-deploy.json'
    }
    $matchesFound = [regex]::Matches($settings, $managedBlock)
    if ($matchesFound.Count -gt 1 -or ($settings.Contains($marker) -and $matchesFound.Count -ne 1)) {
        throw 'The existing remote access block could not be identified safely.'
    }
    $policy = Get-ForwardPolicy ($matchesFound[0].Value) $sshd $config
    $forwardLines = Get-ForwardLines $policy
    $block = @"
$marker
Match User $account
    AuthenticationMethods publickey password
    PasswordAuthentication yes
    AuthorizedKeysFile __PROGRAMDATA__/ssh/wbsm-deploy_authorized_keys
$forwardLines
$endMarker
"@
    $newSettings = if ($matchesFound.Count) {
        [regex]::Replace($settings, $managedBlock, $block)
    } else {
        $settings.TrimEnd() + [Environment]::NewLine + [Environment]::NewLine + $block + [Environment]::NewLine
    }
    # Resolve the stock subsystem beside sshd instead of relying on the service PATH.
    $sftpServer = Join-Path (Split-Path $sshd) 'sftp-server.exe'
    if (Test-Path -LiteralPath $sftpServer -PathType Leaf) {
        $sftpLine = 'Subsystem sftp "{0}"' -f $sftpServer.Replace('\', '/')
        $newSettings = [regex]::Replace($newSettings,
            '(?im)^[ \t]*Subsystem[ \t]+sftp[ \t]+sftp-server(?:\.exe)?[ \t]*(?=\r?$)',
            $sftpLine)
    }
    $changedConfig = $false
    $renamed = $false
    $wasEnabled = $user -and -not $user.Disabled
    $newPassword = $null
    if (-not $user -or $request.action -eq 'password' -or $matchesFound.Count -eq 0 -or
        $matchesFound[0].Value -notmatch '(?m)^ +PasswordAuthentication yes\r?$') {
        $newPassword = if ($request.action -eq 'password' -and $null -ne $request.password) {
            [string]$request.password
        } else {
            "Aa1!" + [Convert]::ToBase64String((New-RandomBytes 9))
        }
        if ($newPassword.Length -eq 0 -or $newPassword -match '[\x00\r\n]') { throw 'Enter a valid password.' }
    }
    try {
        if (-not $user) {
            $computer = New-Object System.DirectoryServices.DirectoryEntry -ArgumentList "WinNT://$env:COMPUTERNAME,computer"
            $created = $computer.Children.Add($account, 'user')
            $created.Properties['Description'].Value = $description
            # Normal account, disabled until SSH configuration passes, password does not expire.
            $created.Properties['UserFlags'].Value = 0x10202
            $created.Invoke('SetPassword', @($newPassword)) | Out-Null
            $created.CommitChanges()
            $entry = $created
        }
        if ($user -and $account -ne $previousName) {
            Rename-Account $previousName $account
            $renamed = $true
            $entry = New-Object System.DirectoryServices.DirectoryEntry -ArgumentList "WinNT://$env:COMPUTERNAME/$account,user"
        }
        if ($newSettings -cne $settings) {
            [IO.File]::WriteAllText($config, $newSettings)
            $changedConfig = $true
        }
        Invoke-Checked $sshd @('-t', '-f', $config) | Out-Null
        $identity = New-Object Security.Principal.NTAccount -ArgumentList $env:COMPUTERNAME,$account
        $sid = $identity.Translate([Security.Principal.SecurityIdentifier]).Value
        $patterns = @('authenticationmethods publickey password', 'passwordauthentication yes',
            'authorizedkeysfile __PROGRAMDATA__/ssh/wbsm-deploy_authorized_keys', 'subsystem sftp .+')
        $verification = 'Check SSH login and SFTP from the development machine.'
        try {
            $effective = (Invoke-Checked $sshd @('-T', '-f', $config, '-C', "user=$account,host=localhost,addr=127.0.0.1")) -join "`n"
        } catch {
            if ($_.Exception.Message -notmatch "ga_init, unable to resolve user $account(?:\s|$)") { throw }
            # The installer can resolve the SID even when sshd test mode cannot obtain a user token.
            $effective = (Invoke-Checked $sshd @('-T', '-f', $config)) -join "`n"
            $patterns = @('subsystem sftp .+')
            $verification = 'SSH syntax and the account SID passed. User-specific authentication still needs a real SSH login test.'
        }
        if ($patterns.Count -gt 1 -or $policy.mode -ne 'disabled') { Assert-ForwardPolicy $effective $policy }
        foreach ($pattern in $patterns) {
            if ($effective -notmatch "(?m)^$pattern\r?$") { throw "Existing SSH settings conflict with enrollment: $pattern" }
        }
        if ($installed -or (Get-OwnedOpenSsh $sshd)) {
            $defaultRule = Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue
            if ($installed -and $defaultRule -and -not $existingFirewallRule) {
                $defaultRule | Set-NetFirewallRule -RemoteAddress LocalSubnet
            } elseif (-not $defaultRule -and
                -not (Get-NetFirewallRule -Name 'WBSM-OpenSSH-In-TCP' -ErrorAction SilentlyContinue)) {
                New-NetFirewallRule -Name 'WBSM-OpenSSH-In-TCP' -DisplayName 'WBSM OpenSSH (local subnet)' `
                    -Description $firewallDescription -Direction Inbound -Action Allow -Protocol TCP -LocalPort 22 -RemoteAddress LocalSubnet -Program $sshd | Out-Null
            }
        }
        if ($changedConfig) { Restart-Service sshd }
        $keygen = Join-Path (Split-Path $sshd) 'ssh-keygen.exe'
        $fingerprints = @(Get-ChildItem -LiteralPath $sshData -Filter 'ssh_host_*_key.pub' |
            ForEach-Object { Invoke-Checked $keygen @('-lf', $_.FullName) })
        $ports = @([regex]::Matches($effective, '(?m)^port (\d+)') | ForEach-Object { [int]$_.Groups[1].Value })
        $addresses = @(Get-NetIPAddress -AddressFamily IPv4 -AddressState Preferred -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' } |
            Sort-Object SkipAsSource, InterfaceIndex |
            Select-Object -ExpandProperty IPAddress -Unique)
        if ($user -and $newPassword) { $entry.Invoke('SetPassword', @($newPassword)) | Out-Null }
        if ($request.action -eq 'enable' -and $null -ne $request.startWithApp) {
            Set-WbsmStartup $request.startWithApp
        } elseif ($installed) {
            Set-Service sshd -StartupType Manual
        }
        Set-AccountDisabled $entry $false
        $connectionInfo = @{ forwarding = $policy; enabled = $true; host = $env:COMPUTERNAME; addresses = $addresses; account = $account;
            ports = $ports; hostKeyFingerprints = $fingerprints; verification = $verification;
            directories = @($grants.directories | Where-Object { $_ }) + @(Get-DirectoryGrants $sid | Select-Object path, permission); services = @($grants.services | Where-Object { $_ }) }
        Save-ConnectionInfo $connectionInfo
        $connectionInfo.password = $newPassword
        Write-Result $connectionInfo
    } catch {
        try {
            if ($entry -and -not $wasEnabled) { Set-AccountDisabled $entry $true }
            if ($renamed) { Rename-Account $account $previousName }
        } finally {
            if ($changedConfig) {
                [IO.File]::WriteAllBytes($config, $original)
                Restart-Service sshd
            }
        }
        throw
    }
} catch {
    $action = if ($request -and $request.action) { $request.action } else { 'request' }
    Write-Result @{ error = "[OpenSSH/$action] $($_.Exception.Message)" }
    exit 1
}
