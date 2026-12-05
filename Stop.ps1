[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
try {
    & (Join-Path $PSScriptRoot 'scripts\news-worker\Stop.ps1')
} finally {
    & (Join-Path $PSScriptRoot 'scripts\financial-r2\Stop.ps1')
}
