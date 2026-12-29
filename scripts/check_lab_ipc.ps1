$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$zip = Join-Path $root 'dist\OpenGuardKids-win-x64.zip'
$expected = '412e29bb8268a5d43c4ca2383223ed78e4ed0179a3cc14080b6e5316a6df845a'
if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected) {
    throw 'Unexpected installer hash. Check the audit version.'
}
$dest = Join-Path $env:TEMP ('OGK-IPC-' + [guid]::NewGuid().ToString('N'))
$kit = Join-Path $dest 'OpenGuardKids-win-x64'
Write-Host "Extracting to $dest"
Expand-Archive -LiteralPath $zip -DestinationPath $dest
$log = Join-Path $dest 'ipc.txt'
"Installer SHA256 $expected" | Set-Content -LiteralPath $log -Encoding UTF8
& "$kit\runtime\python.exe" -B -u "$PSScriptRoot\diagnose_native_ipc.py" 2>&1 |
    ForEach-Object { "$_" } | Tee-Object -Variable results
$code = $LASTEXITCODE
$results | Add-Content -LiteralPath $log -Encoding UTF8
Write-Host "IPC exit $code. Evidence: $log"
if ($code -ne 0) { throw 'IPC check failed. Keep the log. Do not install yet.' }
