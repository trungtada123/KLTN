[CmdletBinding()]
param(
  [switch]$CheckOnly, [switch]$Automatic, [switch]$Restart, [switch]$StopOnly,
  [string]$PythonPath = '', [string]$EnvFile = ''
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = if ($PythonPath) { (Resolve-Path -LiteralPath $PythonPath).Path } else { Join-Path $repoRoot 'backend\.venv\Scripts\python.exe' }
$workerArgs = @('-m', 'app.integrations.telegram')
$processArgs = @('-m', 'app.integrations.telegram')
if ($EnvFile) {
  $resolvedEnvFile = (Resolve-Path -LiteralPath $EnvFile).Path
  $workerArgs += @('--env-file', $resolvedEnvFile)
  $processArgs += @('--env-file', ('"' + $resolvedEnvFile + '"'))
}
$runtime = Join-Path $repoRoot '.runtime'
$env:PYTHONPATH = Join-Path $repoRoot 'backend'
$env:PYTHONIOENCODING = 'utf-8'
if (-not (Test-Path -LiteralPath $python)) { throw 'Backend Python environment is missing.' }
$basePython = (& $python -c 'import sys; print(sys._base_executable)').Trim()
$pythonPaths = @($python, $basePython)
$pidFile = Join-Path $runtime 'launch-telegram.pid'
if (($Restart -or $StopOnly) -and -not $CheckOnly) {
  if (Test-Path -LiteralPath $pidFile) {
    $previousId = 0
    if ([int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$previousId)) {
      $previous = Get-CimInstance Win32_Process -Filter "ProcessId=$previousId" -ErrorAction SilentlyContinue
      if ($previous -and $previous.ExecutablePath -in $pythonPaths -and $previous.CommandLine -match ' -m app\.integrations\.telegram(?:\s|$)') {
        # Windows venv launchers can own a second Python process doing the work.
        $children = Get-CimInstance Win32_Process -Filter "ParentProcessId=$previousId" -ErrorAction SilentlyContinue
        foreach ($child in $children) {
          if ($child.ExecutablePath -in $pythonPaths -and $child.CommandLine -match ' -m app\.integrations\.telegram(?:\s|$)') {
            Stop-Process -Id $child.ProcessId -Force
          }
        }
        Stop-Process -Id $previousId -Force
        Write-Host '[OK] Previous Telegram worker stopped. State and watchlists are preserved.'
      }
    }
  }
  if ($StopOnly) { exit 0 }
}
$reportText = & $python @workerArgs --check
if ($LASTEXITCODE -ne 0) { throw 'Telegram configuration is invalid. No token is printed.' }
$report = $reportText | ConvertFrom-Json
if ($CheckOnly) { $reportText; exit 0 }
if (-not $report.enabled) { Write-Host '[INFO] Telegram disabled; set TELEGRAM_ENABLED=true in local .env.'; exit 0 }
if ($report.runtime_mode -ne 'worker') {
  if ($Automatic) { Write-Host '[INFO] Telegram embedded mode is managed by API startup.'; exit 0 }
  throw 'Set TELEGRAM_RUNTIME_MODE=worker before starting the separate Telegram worker.'
}
if (-not $report.token_format_valid -or -not $report.allowlist_valid -or -not $report.web_url_valid -or -not $report.state_path_configured) {
  throw 'Telegram requires a valid local token, web URL, state path and optional numeric allowlist. Use -CheckOnly.'
}
try { Invoke-WebRequest -Uri "http://127.0.0.1:$($report.backend_port)/api/v1/health" -UseBasicParsing -TimeoutSec 3 | Out-Null }
catch { throw 'Backend is not available. Start FinAgent first.' }
New-Item -ItemType Directory -Path $runtime -Force | Out-Null
if (Test-Path -LiteralPath $pidFile) {
  $workerId = 0
  if ([int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$workerId)) {
    $existing = Get-CimInstance Win32_Process -Filter "ProcessId=$workerId" -ErrorAction SilentlyContinue
    if ($existing -and $existing.ExecutablePath -in $pythonPaths -and $existing.CommandLine -match ' -m app\.integrations\.telegram(?:\s|$)') {
      Write-Host "[OK] Telegram worker already running (PID $workerId). Configuration changes require restarting this worker."
      exit 0
    }
  }
}
$worker = Start-Process -FilePath $python -WindowStyle Hidden -WorkingDirectory (Join-Path $repoRoot 'backend') -ArgumentList $processArgs -RedirectStandardOutput (Join-Path $runtime 'telegram-worker.stdout.log') -RedirectStandardError (Join-Path $runtime 'telegram-worker.stderr.log') -PassThru
if ($worker.WaitForExit(1500)) { throw 'Telegram worker exited. Check its sanitized log; do not post your .env.' }
$workerProcessId = $worker.Id
$children = Get-CimInstance Win32_Process -Filter "ParentProcessId=$($worker.Id)" -ErrorAction SilentlyContinue
foreach ($child in $children) {
  if ($child.ExecutablePath -in $pythonPaths -and $child.CommandLine -match ' -m app\.integrations\.telegram(?:\s|$)') {
    $workerProcessId = $child.ProcessId
    break
  }
}
[IO.File]::WriteAllText($pidFile, [string]$workerProcessId)
Write-Host "[OK] Telegram worker started (PID $workerProcessId). Telegram handshake is reported in its sanitized log."
