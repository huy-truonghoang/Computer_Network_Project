# Chỉ đo OpenGuardKidsAgent. Không đổi Recovery, không khóa desktop, không xóa DB.
$ErrorActionPreference = 'Stop'
$serviceName = 'OpenGuardKidsAgent'
$repoRoot = Split-Path -Parent $PSScriptRoot
$resultPath = Join-Path $repoRoot 'data/local/benchmark_service_latest.json'
$result = [ordered]@{
    service = $serviceName
    started = (Get-Date).ToString('o')
    finished = $null
    metrics_scope = 'SCM status transitions; CPU and RAM observed over 3 seconds per cycle'
    cycles = @()
    passed = $false
    error = $null
    final_state = $null
}

function Wait-ServiceState([System.ServiceProcess.ServiceController]$Controller, [string]$Desired, [int]$Seconds = 15) {
    $timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        $Controller.Refresh()
        if ($Controller.Status.ToString() -eq $Desired) { return }
        Start-Sleep -Milliseconds 50
    } while ($timer.Elapsed.TotalSeconds -lt $Seconds)
    throw "Timed out waiting for $serviceName to reach $Desired"
}

try {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Administrator permission is required for Start/Stop benchmarking.'
    }
    $controller = Get-Service -Name $serviceName
    if ($controller.Status -ne 'Stopped') {
        Stop-Service -Name $serviceName
        Wait-ServiceState $controller 'Stopped'
    }
    for ($index = 1; $index -le 3; $index++) {
        Start-Sleep -Milliseconds 500
        $timer = [Diagnostics.Stopwatch]::StartNew()
        Start-Service -Name $serviceName
        Wait-ServiceState $controller 'Running'
        $startMs = $timer.Elapsed.TotalMilliseconds
        $serviceInfo = Get-CimInstance Win32_Service -Filter "Name='$serviceName'"
        $agentProcessId = [int]$serviceInfo.ProcessId
        if ($agentProcessId -le 0) { throw 'Service has no running process.' }
        $before = Get-Process -Id $agentProcessId
        $cpuBefore = $before.TotalProcessorTime.TotalMilliseconds
        $observe = [Diagnostics.Stopwatch]::StartNew()
        Start-Sleep -Seconds 3
        $controller.Refresh()
        if ($controller.Status -ne 'Running') { throw 'Service stopped during observation; check Tray.' }
        $after = Get-Process -Id $agentProcessId
        $cpuPercent = 100 * ($after.TotalProcessorTime.TotalMilliseconds - $cpuBefore) / $observe.Elapsed.TotalMilliseconds
        $ramMb = $after.WorkingSet64 / 1MB
        $timer.Restart()
        Stop-Service -Name $serviceName
        Wait-ServiceState $controller 'Stopped'
        $result.cycles += [ordered]@{
            cycle = $index
            pid = $agentProcessId
            start_to_running_ms = [Math]::Round($startMs, 2)
            stop_to_stopped_ms = [Math]::Round($timer.Elapsed.TotalMilliseconds, 2)
            working_set_mb = [Math]::Round($ramMb, 2)
            cpu_percent_one_core = [Math]::Round($cpuPercent, 2)
        }
    }
    $result.passed = $true
}
catch {
    $result.error = $_.Exception.Message
}
finally {
    try {
        $controller = Get-Service -Name $serviceName
        if ($controller.Status -ne 'Stopped') {
            Stop-Service -Name $serviceName
            Wait-ServiceState $controller 'Stopped'
        }
        $controller.Refresh()
        $result.final_state = $controller.Status.ToString()
    }
    catch { $result.error = "$($result.error) Cleanup: $($_.Exception.Message)" }
    $result.finished = (Get-Date).ToString('o')
    $result.passed = $result.passed -and (-not $result.error) -and ($result.final_state -eq 'Stopped')
    $result | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $resultPath -Encoding UTF8
}
