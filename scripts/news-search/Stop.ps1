[CmdletBinding()]
param([string]$Distribution = 'FinAgentFinalV1')

$ErrorActionPreference = 'Stop'
$manager = Join-Path $PSScriptRoot 'manage.py'
$linuxPath = & wsl.exe -d $Distribution -u root -- wslpath -a ($manager.Replace('\', '/'))
if ($LASTEXITCODE -ne 0 -or -not $linuxPath) {
    throw 'Could not resolve the helper manager path inside the selected WSL distro.'
}
$linuxManager = $linuxPath.Trim()
& wsl.exe -d $Distribution -u root -- /usr/bin/python3 $linuxManager stop
if ($LASTEXITCODE -ne 0) { throw 'News search helper was not stopped; its recorded identity did not match.' }
