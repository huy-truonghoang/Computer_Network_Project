# Chỉ chạy trên máy lab/VM được đồng ý, PowerShell Administrator.
# Yêu cầu: Service đã install và Tray đang hiển thị trong phiên người dùng.
$ErrorActionPreference = 'Stop'
$serviceName = 'OpenGuardKidsAgent'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'Open PowerShell as Administrator on the lab machine.'
}
# Console và Service dùng cùng tên Pipe, nên chỉ được chạy một server.
$consoleAgents = @()
try {
    $consoleAgents = @(Get-CimInstance Win32_Process -ErrorAction Stop | Where-Object {
        $_.Name -match '^python(w|[0-9.]+)?\.exe$' -and
        $_.CommandLine -match 'agent[./\\]ogk_agent[./\\](service[./\\]console|tray[./\\]fake_service)'
    })
}
catch {
    Write-Warning 'Could not check console processes. Ensure Agent console is stopped.'
}
if ($consoleAgents.Count -gt 0) {
    $processIds = ($consoleAgents | ForEach-Object { $_.ProcessId }) -join ', '
    throw "Agent console/fake server is still running (PID: $processIds). Press Ctrl+C in its terminal; keep only Tray running."
}
$service = Get-Service -Name $serviceName
if ($service.Status -ne 'Stopped') {
    throw 'Service must be Stopped before this smoke test.'
}
try {
    Start-Service -Name $serviceName
    $service.WaitForStatus('Running', [TimeSpan]::FromSeconds(10))
    Write-Output 'Service reached Running. Observing for 4 seconds...'
    Start-Sleep -Seconds 4
    $service.Refresh()
    if ($service.Status -ne 'Running') {
        throw 'Service stopped early; check Tray and agent.log.'
    }
    $repoRoot = Split-Path -Parent $PSScriptRoot
    $clientScript = Join-Path $repoRoot 'tests/agent/pipe_client.py'
    $clientOutput = & python $clientScript get_status
    if ($LASTEXITCODE -ne 0) {
        throw 'IPC check failed; run the lab smoke test as the same account as Tray.'
    }
    $response = ($clientOutput | Select-Object -Last 1) | ConvertFrom-Json
    if (-not $response.ok -or $response.data.activity_source -ne 'tray' -or -not $response.data.tray_report_ready) {
        throw 'Service did not receive a fresh report from a ready Tray.'
    }
    Write-Output 'PASS: Start, Running, secure IPC and fresh Tray report.'
}
finally {
    $service.Refresh()
    if ($service.Status -ne 'Stopped') {
        Stop-Service -Name $serviceName
        $service.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(20))
    }
    Write-Output 'Service is Stopped after the smoke test.'
}
