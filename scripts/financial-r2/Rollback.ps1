[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
# Operational rollback disables BCTC; it never switches branches or resets files.
& (Join-Path $PSScriptRoot 'Stop.ps1')
if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) { throw 'Stop failed; rollback was not continued.' }
& (Join-Path $PSScriptRoot 'Start.ps1') -DisableFinancialReports
