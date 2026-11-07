[CmdletBinding()]
param()
. (Join-Path $PSScriptRoot 'Common.ps1')
$taskContext = Get-MainR2Context
$taskFrontend = Get-OwnedMainR2Frontend $taskContext
if ($taskFrontend) {
    Stop-Process -Id $taskFrontend.Id -ErrorAction Stop
    Remove-Item -LiteralPath (Join-Path $taskContext.Local 'frontend.json') -ErrorAction SilentlyContinue
}
Invoke-MainR2Manager $taskContext 'stop'
Write-Host 'Only recorded main web/API processes stopped. Database and frozen releases were kept.'
