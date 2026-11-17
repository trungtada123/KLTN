[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\financial-r2\Common.ps1')
$etlContext = Get-MainR2Context
& wsl.exe -d $etlContext.Distro -u root --exec $etlContext.Python "$($etlContext.LinuxRepo)/scripts/market-etl/migrate.py"
if ($LASTEXITCODE -ne 0) { throw 'Database migration failed. Check the configured local database.' }
