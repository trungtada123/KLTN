[CmdletBinding()]
param([ValidateRange(1,604800)][int]$DurationSeconds = 86400)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\financial-r2\Common.ps1')
$taskContext = Get-MainR2Context
$taskStamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfff')
$taskOutput = "artifacts/qa/market-soak/$taskStamp.json"
& wsl.exe -d $taskContext.Distro -u root --cd "$($taskContext.LinuxRepo)/backend" --exec $taskContext.Python "$($taskContext.LinuxRepo)/scripts/qa/measure_market_soak.py" --duration-seconds $DurationSeconds --interval-seconds 60 --output $taskOutput
if ($LASTEXITCODE -ne 0) { throw 'Market soak observation failed; inspect the local configuration and database.' }
Write-Host "Observation saved to $taskOutput and its .jsonl journal. Review samples and errors; finished is not an automatic acceptance pass."
