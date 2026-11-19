[CmdletBinding()]
param([switch]$DisableFinancialReports)

. (Join-Path $PSScriptRoot 'Common.ps1')
$taskContext = Get-MainR2Context
$taskFinancial = -not $DisableFinancialReports
$taskFrontend = Get-OwnedMainR2Frontend $taskContext
$taskFrontendRecordPath = Join-Path $taskContext.Local 'frontend.json'
if ($taskFrontend) {
    $taskPrevious = Get-Content -LiteralPath $taskFrontendRecordPath -Raw | ConvertFrom-Json
    $taskPreviousFrontendPort = if ($taskPrevious.PSObject.Properties['frontend_port']) { $taskPrevious.frontend_port } else { 5173 }
    $taskPreviousBackendPort = if ($taskPrevious.PSObject.Properties['backend_port']) { $taskPrevious.backend_port } else { 8000 }
    if ($taskPreviousFrontendPort -ne $taskContext.FrontendPort -or $taskPreviousBackendPort -ne $taskContext.BackendPort) {
        throw 'The recorded frontend uses different ports. Stop it before changing ports.'
    }
}
foreach ($taskListener in @(Get-NetTCPConnection -State Listen -LocalPort $taskContext.FrontendPort -ErrorAction SilentlyContinue)) {
    if (-not $taskFrontend -or $taskListener.OwningProcess -ne $taskFrontend.Id) {
        throw "Port $($taskContext.FrontendPort) belongs to another application. Stop the previous main launcher separately."
    }
}
$taskStatusRaw = Invoke-MainR2Manager $taskContext 'status' $taskFinancial
$taskStatus = $taskStatusRaw | ConvertFrom-Json
if (@(Get-NetTCPConnection -State Listen -LocalPort $taskContext.BackendPort -ErrorAction SilentlyContinue).Count -gt 0 -and -not $taskStatus.owned_backend_running) {
    throw "Port $($taskContext.BackendPort) belongs to another application. Stop the previous main launcher separately."
}
$taskNode = (Get-Command node.exe -ErrorAction Stop).Source
& $taskNode -e "require.resolve('vite', { paths: [process.argv[1]] })" $taskContext.Frontend 2>$null
if ($LASTEXITCODE -ne 0) {
    throw 'Run pnpm install --frozen-lockfile in the repository root before starting.'
}
$taskBackendStartedHere = $false
$taskFrontendStartedHere = $false
try {
    Invoke-MainR2Manager $taskContext 'start' $taskFinancial
    $taskBackendStartedHere = -not $taskStatus.owned_backend_running
    if (-not $taskFrontend) {
        New-Item -ItemType Directory -Force -Path $taskContext.Local | Out-Null
        $taskArguments = @($taskContext.FrontendScript, $taskContext.Frontend, (Join-Path $taskContext.Local 'vite-cache'), $taskContext.FrontendPort, $taskContext.BackendPort) | ForEach-Object { '"' + $_ + '"' }
        $taskFrontend = Start-Process -FilePath $taskNode -ArgumentList $taskArguments -WorkingDirectory $taskContext.Frontend -WindowStyle Hidden -RedirectStandardOutput (Join-Path $taskContext.Local 'frontend.stdout.log') -RedirectStandardError (Join-Path $taskContext.Local 'frontend.stderr.log') -PassThru
        $taskFrontendTicks = $taskFrontend.StartTime.ToUniversalTime().Ticks.ToString()
        $taskFrontendStartedHere = $true
        @{
            pid=$taskFrontend.Id; start_ticks=$taskFrontendTicks; repo=$taskContext.Repo
            frontend_port=$taskContext.FrontendPort; backend_port=$taskContext.BackendPort
        } | ConvertTo-Json | Set-Content -LiteralPath $taskFrontendRecordPath -Encoding UTF8
    }
    $taskReady = $false
    for ($taskAttempt=0; $taskAttempt -lt 40; $taskAttempt++) {
        $taskFrontend.Refresh()
        if ($taskFrontend.HasExited) { throw 'Frontend exited; read scripts/financial-r2/local/frontend.stderr.log.' }
        try {
            $taskResponse = Invoke-WebRequest -Uri "http://127.0.0.1:$($taskContext.FrontendPort)/api/v1/health" -UseBasicParsing -TimeoutSec 2
            if ($taskResponse.StatusCode -eq 200) { $taskReady=$true; break }
        } catch { }
        Start-Sleep -Milliseconds 500
    }
    if (-not $taskReady) { throw 'Frontend proxy did not become ready; inspect its local logs.' }
} catch {
    $taskStartupError = $_
    # Roll back only processes created by this invocation, never a reused API.
    if ($taskFrontendStartedHere) {
        $taskCurrent = Get-Process -Id $taskFrontend.Id -ErrorAction SilentlyContinue
        if ($taskCurrent -and $taskCurrent.StartTime.ToUniversalTime().Ticks.ToString() -eq $taskFrontendTicks) {
            $taskDetails = Get-CimInstance Win32_Process -Filter "ProcessId=$($taskFrontend.Id)"
            if ($taskDetails.Name -eq 'node.exe' -and $taskDetails.CommandLine.Contains($taskContext.FrontendScript) -and $taskDetails.CommandLine.Contains($taskContext.Frontend)) {
                Stop-Process -Id $taskFrontend.Id -ErrorAction SilentlyContinue
                Remove-Item -LiteralPath $taskFrontendRecordPath -ErrorAction SilentlyContinue
            }
        }
    }
    if ($taskBackendStartedHere) {
        try { Invoke-MainR2Manager $taskContext 'stop' $taskFinancial }
        catch { Write-Warning 'New backend cleanup did not complete; use Stop.ps1 after inspecting local state.' }
    }
    throw $taskStartupError
}
Write-Host "Main chat ready at http://127.0.0.1:$($taskContext.FrontendPort)/chat"
if ($taskFinancial) { Write-Host 'BCTC R2 enabled. The first question may load the worker.' } else { Write-Host 'BCTC disabled; market and news retain their .env source configuration.' }
Write-Host 'Market collector follows MARKET_AUTO_ENABLED and MARKET_DATA_MODE; inspect /api/v1/market/full/status.'
