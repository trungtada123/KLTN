# Poll only the local catalogue. Do not submit a chat turn or spend a model call.
[CmdletBinding()]
param(
    [ValidateRange(1, 65535)][int]$ApiPort = 8000,
    [ValidateRange(1, 600)][int]$WaitSeconds = 150,
    [ValidateRange(1, 100000)][int]$MinimumDocuments = 1
)

$ErrorActionPreference = "Stop"
$headers = @{ "X-Conversation-Key" = [guid]::NewGuid().ToString("N") }
$url = "http://localhost:$ApiPort/api/v1/financial-reports"
$watch = [Diagnostics.Stopwatch]::StartNew()
do {
    try {
        $catalog = Invoke-RestMethod -Uri $url -Headers $headers -TimeoutSec 5
    } catch {
        $state = "catalog unavailable"
        Start-Sleep -Seconds 1
        continue
    }
    $ready = @($catalog.documents | Where-Object { $_.status -eq "ready" }).Count
    $state = "worker=$($catalog.worker_startup) ready_documents=$ready"
    if ($catalog.enabled -and $catalog.worker_startup -eq "ready" -and $ready -ge $MinimumDocuments) {
        Write-Output $state
        return
    }
    Start-Sleep -Seconds 1
} while ($watch.Elapsed.TotalSeconds -lt $WaitSeconds)
throw "Financial preflight failed ($state). Check the API and FINANCIAL_REPORTS_PREWARM."
