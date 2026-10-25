[CmdletBinding()]
param([int]$HistoryDays = 1000, [int]$MarketIntervalSeconds = 30, [int]$NewsIntervalSeconds = 1800)
$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$backendRoot = Join-Path $projectRoot 'backend'
$pythonPath = Join-Path $backendRoot '.venv\Scripts\python.exe'
$runtimeRoot = Join-Path $projectRoot '.runtime'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Python virtualenv missing.' }
New-Item -ItemType Directory -Path $runtimeRoot -Force | Out-Null
$env:PYTHONPATH = $backendRoot
$env:PYTHONIOENCODING = 'utf-8'
function Start-DataWorker([string]$Name, [string[]]$WorkerArgs, [string]$PidFileName) {
    $pidPath = Join-Path $runtimeRoot $PidFileName
    if (Test-Path -LiteralPath $pidPath) {
        $savedId = 0
        if ([int]::TryParse((Get-Content -LiteralPath $pidPath -Raw).Trim(), [ref]$savedId)) {
            $existing = Get-CimInstance Win32_Process -Filter "ProcessId=$savedId" -ErrorAction SilentlyContinue
            if ($existing -and $existing.CommandLine -match 'app.workers' -and $existing.CommandLine -match "--$Name\b") {
                Write-Host "$Name worker is already running (PID $savedId)."
                return
            }
        }
    }
    $process = Start-Process -FilePath $pythonPath -ArgumentList $WorkerArgs -WorkingDirectory $backendRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeRoot "$Name-worker.stdout.log") -RedirectStandardError (Join-Path $runtimeRoot "$Name-worker.stderr.log") -PassThru
    $process.Id | Set-Content -LiteralPath $pidPath
    Write-Host "$Name worker started (PID $($process.Id))."
}
Start-DataWorker 'market' @('-m','app.workers','--market','--interval-seconds',"$MarketIntervalSeconds",'--history-days',"$HistoryDays",'--status-path',(Join-Path $runtimeRoot 'ssi-market.status.json')) 'launch-ssi-market.pid'
Start-DataWorker 'news' @('-m','app.workers','--news','--interval-seconds',"$NewsIntervalSeconds") 'launch-news.pid'
Write-Host 'SSI credentials are required for real market data. Missing credentials never trigger fixture fallback.'
Write-Host 'News uses live approved RSS and persisted evidence.'
