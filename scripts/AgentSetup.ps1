# Windows PowerShell 5.1, x64. No global execution policy, PATH or certificate changes.
[CmdletBinding()]
param([Parameter(Mandatory,Position=0)][ValidateSet("Install","Uninstall","Check","Status","Update")][string]$Action)
$ErrorActionPreference = 'Stop'
$kit = Split-Path $PSScriptRoot -Parent
$dest = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'OpenGuardKids'
$dataDir = Join-Path ([Environment]::GetFolderPath('CommonApplicationData')) 'OpenGuardKids'
$name = 'OpenGuardKidsAgent'
$trayTask = 'OpenGuardKids-Tray'
$startTask = 'OpenGuardKids-Service'
$python = Join-Path $dest 'runtime\python.exe'
$tray = Join-Path $dest 'runtime\pythonw.exe'
$setup = Join-Path $dest 'scripts\setup_agent.py'
$service = Join-Path $dest 'agent\ogk_agent\service\windows_service.py'
$image = '"{0}" -B "{1}"' -f $python,$service
$sc = Join-Path $env:SystemRoot 'System32\sc.exe'
function Invoke-AgentTool {
    & $python -B @args
    if ($LASTEXITCODE -ne 0) { throw "Agent tool failed ($LASTEXITCODE)" }
}
function Assert-PlainTree([string]$path) {
    $entry = Get-Item -LiteralPath $path -Force
    if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Refusing link $path" }
    if ($entry.PSIsContainer) {
        foreach ($child in Get-ChildItem -LiteralPath $path -Force) {
            if ($child.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Refusing link $child" }
            if ($child.PSIsContainer) { Assert-PlainTree $child.FullName }
        }
    }
}
function Get-AgentService {
    Get-CimInstance Win32_Service -Filter "Name='$name'"
}
function Get-AgentTasks {
    Get-ScheduledTask -TaskPath '\' | Where-Object { $_.TaskName -in @($trayTask,$startTask) }
}
if (-not [Environment]::Is64BitProcess) { throw 'Use x64 Windows PowerShell' }
if ($Action -eq 'Check') {
    & (Join-Path $kit 'runtime\python.exe') -B (Join-Path $kit 'scripts\setup_agent.py') check
    exit $LASTEXITCODE
}
if ($Action -eq 'Status') {
    Get-AgentService | Select-Object Name,State,StartName,PathName
    Get-AgentTasks | Select-Object TaskName,State
    & $sc qfailure $name
    Get-DnsClientServerAddress | Select-Object InterfaceAlias,AddressFamily,ServerAddresses
    exit $LASTEXITCODE
}
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Run Install.cmd or Uninstall.cmd as administrator on the authorized test computer.'
}
if ($env:ProgramData -ne (Split-Path $dataDir -Parent) -or $env:OGK_SERVICE_CONFIG) {
    throw 'Unexpected ProgramData or custom service configuration'
}
$existing = Get-AgentService
$tasks = @(Get-AgentTasks)
if ($Action -eq 'Update') {
    if (!$existing -or $existing.PathName -ne $image -or $existing.StartName -ne 'LocalSystem' -or
        $tasks.Count -ne 2 -or $kit.StartsWith($dest,[StringComparison]::OrdinalIgnoreCase)) {
        throw 'Expected an installed OpenGuard Kids service and both logon tasks. Use a separate extracted kit.'
    }
    Assert-PlainTree $dest
    Assert-PlainTree $kit
    Assert-PlainTree $dataDir
    $config = Get-Content -LiteralPath "$dataDir\service_config.json" -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($config.installed -ne $true -or $config.data_dir -ne $dataDir) { throw 'Unexpected Agent storage' }
    foreach ($task in $tasks) {
        $expected = if ($task.TaskName -eq $trayTask) { $tray } else { $sc }
        if ($task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne $expected -or $task.State -ne 'Ready') {
            throw 'Sign out of the child account before updating. Both original tasks must be Ready.'
        }
    }
    if (Get-Process -Name pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $tray }) {
        throw 'Sign out of the child account first.'
    }
    $id = [guid]::NewGuid().ToString('N')
    $stage = "$dest.stage-$id"
    $backup = "$dest.previous-$id"
    New-Item -ItemType Directory -Path $stage | Out-Null
    Copy-Item -LiteralPath "$kit\SHA256SUMS" -Destination $stage
    foreach ($line in [IO.File]::ReadAllLines("$stage\SHA256SUMS")) {
        if ($line -notmatch '^([a-f0-9]{64})  (.+)$') { throw 'Malformed manifest' }
        $hash = $Matches[1]
        $relative = $Matches[2]
        $target = [IO.Path]::GetFullPath([IO.Path]::Combine($stage,$relative))
        if (!$target.StartsWith("$stage\",[StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe package path' }
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target)) | Out-Null
        [IO.File]::Copy([IO.Path]::Combine($kit,$relative),$target)
        if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $hash) { throw "Corrupt package $relative" }
    }
    & "$stage\runtime\python.exe" -B "$stage\scripts\setup_agent.py" check
    if ($LASTEXITCODE -ne 0) { throw 'Staged Agent failed self-check' }
    if ($existing.State -ne 'Stopped') { Stop-Service -Name $name -ErrorAction Stop }
    Invoke-AgentTool $setup restore
    [IO.Directory]::Move($dest,$backup)
    try {
        [IO.Directory]::Move($stage,$dest)
        Invoke-AgentTool $setup check
    } catch {
        if (Test-Path -LiteralPath $dest) { [IO.Directory]::Move($dest,$stage) }
        [IO.Directory]::Move($backup,$dest)
        throw
    }
    Write-Host "Updated. Previous binaries: $backup. Log in as the child to start Tray and Service."
    exit 0
}
if ($Action -eq 'Uninstall') {
    if (!(Test-Path -LiteralPath "$dest\SHA256SUMS") -or $kit.StartsWith($dest,[StringComparison]::OrdinalIgnoreCase)) {
        throw 'Use the extracted installer kit, not an installed or unrelated directory.'
    }
    Assert-PlainTree $dest
    if ($existing -and $existing.PathName -ne $image) { throw 'Different Service executable; aborting.' }
    if (Test-Path -LiteralPath $dataDir) {
        Assert-PlainTree $dataDir
        $configPath = Join-Path $dataDir 'service_config.json'
        if (!(Test-Path -LiteralPath $configPath -PathType Leaf)) { throw 'Missing installation config' }
        $config = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($config.installed -ne $true -or $config.data_dir -ne $dataDir) { throw 'Unrelated Agent data. Aborting.' }
    }
    foreach ($task in $tasks) {
        $expected = if ($task.TaskName -eq $trayTask) { $tray } else { $sc }
        if ($task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne $expected -or
            ($expected -eq $sc -and $task.Actions[0].Arguments -ne "start $name")) { throw 'Unexpected task' }
    }
    if ((Read-Host 'Stop Agent, restore its DNS and remove this installation? Type REMOVE') -ne 'REMOVE') { exit 1 }
    foreach ($task in $tasks) {
        Unregister-ScheduledTask -TaskName $task.TaskName -TaskPath '\' -Confirm:$false
    }
    if ($existing -and $existing.State -ne 'Stopped') { Stop-Service -Name $name -ErrorAction Stop }
    if (Test-Path -LiteralPath $dataDir) {
        Assert-PlainTree $dataDir
        Invoke-AgentTool $setup restore
    }
    if ($existing) {
        & $sc delete $name
        if ($LASTEXITCODE) { throw 'Service removal failed; keep the backup.' }
    }
    Get-Process -Name pythonw -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $tray } | Stop-Process -Force
    if ((Resolve-Path -LiteralPath $dest).Path -ne $dest) { throw 'Unexpected install path' }
    if (Test-Path -LiteralPath $dataDir) {
        if ((Resolve-Path -LiteralPath $dataDir).Path -ne $dataDir) { throw 'Unexpected data path' }
        if ((Read-Host 'Delete local pairing, database, logs and DNS backups too? Type ERASE or Enter to keep') -eq 'ERASE') {
            Remove-Item -LiteralPath $dataDir -Recurse -Force
        } else { Write-Host "Protected data retained at $dataDir. Fresh installation requires a clean data directory." }
    }
    Remove-Item -LiteralPath $dest -Recurse -Force
    Write-Host 'Uninstalled. Revoke the device on Server.'
    exit 0
}
if ($existing -or $tasks.Count -or (Test-Path -LiteralPath $dest) -or (Test-Path -LiteralPath $dataDir)) {
    throw 'Existing service, task, program or data detected. No overwrite or automatic migration.'
}
$account = Read-Host 'Standard Windows account running Tray (COMPUTER\username)'
$sid = ([Security.Principal.NTAccount]$account).Translate([Security.Principal.SecurityIdentifier]).Value
if ($sid -eq $identity.User.Value -or $sid -notlike 'S-1-5-21-*') { throw 'Choose a separate standard Windows user account' }
$admins = Get-LocalGroupMember -SID 'S-1-5-32-544' -ErrorAction Stop
if ($sid -in @($admins | ForEach-Object { $_.SID.Value })) { throw 'The Tray account must not be an administrator' }
Assert-PlainTree $kit
New-Item -ItemType Directory -Path $dest | Out-Null
try {
    Copy-Item -LiteralPath "$kit\SHA256SUMS" -Destination $dest
    foreach ($line in [IO.File]::ReadAllLines("$dest\SHA256SUMS")) {
        if ($line -notmatch '^([a-f0-9]{64})  (.+)$') { throw 'Malformed manifest' }
        $hash = $Matches[1]
        $relative = $Matches[2]
        $target = [IO.Path]::GetFullPath([IO.Path]::Combine($dest, $relative))
        if (!$target.StartsWith("$dest\",[StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe package path' }
        [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target)) | Out-Null
        [IO.File]::Copy([IO.Path]::Combine($kit,$relative),$target)
        if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $hash) { throw "Corrupt package $relative" }
    }
    Invoke-AgentTool $setup check
    Invoke-AgentTool $setup install $sid
    New-Service -Name $name -DisplayName 'OpenGuard Kids Agent' -BinaryPathName $image -StartupType Manual | Out-Null
    Invoke-AgentTool $service recovery
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
    $actionTray = New-ScheduledTaskAction -Execute $tray -Argument '-B -m agent.ogk_agent.tray.tray_ui_custom' -WorkingDirectory $dest
    $user = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $trayTask -TaskPath '\' -Trigger $trigger -Action $actionTray -Principal $user -Settings $settings | Out-Null
    $trigger.Delay = 'PT12S'
    $start = New-ScheduledTaskAction -Execute $sc -Argument "start $name"
    $system = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount
    Register-ScheduledTask -TaskName $startTask -TaskPath '\' -Trigger $trigger -Action $start -Principal $system -Settings $settings | Out-Null
    Write-Host 'Installed. Sign out and sign in to the selected Windows account to launch Tray and Service.'
} catch {
    Write-Warning 'Installation incomplete. Use Uninstall.cmd from this kit to remove partial installation before retrying.'
    throw
}
