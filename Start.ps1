[CmdletBinding()]
param([switch]$EnableFinancialReports, [switch]$DisableFinancialReports, [switch]$DisableNewsWorker)
$ErrorActionPreference = 'Stop'
if ($EnableFinancialReports -and $DisableFinancialReports) {
    throw 'Choose either EnableFinancialReports or DisableFinancialReports.'
}
. (Join-Path $PSScriptRoot 'scripts\financial-r2\Common.ps1')
$taskContext = Get-MainR2Context
& wsl.exe -d $taskContext.Distro -u root --exec $taskContext.Python "$($taskContext.LinuxRepo)/scripts/market-etl/setup.py" --repo $taskContext.LinuxRepo --distro $taskContext.Distro --start-database
if ($LASTEXITCODE -ne 0) { throw 'Managed local database could not start.' }
& (Join-Path $PSScriptRoot 'scripts\market-etl\Migrate.ps1')
& (Join-Path $PSScriptRoot 'scripts\financial-r2\Start.ps1') -DisableFinancialReports:$DisableFinancialReports
if (-not $DisableNewsWorker) {
    & (Join-Path $PSScriptRoot 'scripts\news-worker\Start.ps1')
}
Write-Host "Market at http://127.0.0.1:$($taskContext.FrontendPort)/market"
Write-Host "Collector progress at http://127.0.0.1:$($taskContext.BackendPort)/api/v1/market/full/status"
Write-Host 'History loads in the background; inspect progress at the status URL and diagnostics in the separate admin website (docs/runbooks/admin-console.md).'
