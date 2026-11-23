[CmdletBinding()]
param(
    [ValidateRange(1,86400)][int]$DurationSeconds = 120,
    [ValidateRange(0,86400)][int]$WaitForTradeSeconds = 0
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\financial-r2\Common.ps1')
$taskContext = Get-MainR2Context
$taskStamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfff')
$taskOutput = "artifacts/qa/live-market/$taskStamp.json"
& wsl.exe -d $taskContext.Distro -u root --cd "$($taskContext.LinuxRepo)/backend" --exec $taskContext.Python "$($taskContext.LinuxRepo)/scripts/qa/measure_live_market.py" --duration $DurationSeconds --wait-for-trade-seconds $WaitForTradeSeconds --output $taskOutput
if ($LASTEXITCODE -ne 0) { throw 'Live observation failed; inspect the local configuration and database.' }
Write-Host "Observation saved to $taskOutput. Check outcome and fresh_in_session_trade_rows; an idle connection does not prove live trades."
