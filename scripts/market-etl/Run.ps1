[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\financial-r2\Common.ps1')
$etlContext = Get-MainR2Context
& wsl.exe -d $etlContext.Distro -u root --cd "$($etlContext.LinuxRepo)/backend" --exec $etlContext.Python -m app.workers --market --once --history-days 400 --tickers HPG FPT TCB ACB VCB
if ($LASTEXITCODE -ne 0) { throw 'Market ETL is incomplete. Inspect ETL receipts on the separate admin website (docs/runbooks/admin-console.md).' }
