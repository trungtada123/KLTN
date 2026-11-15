[CmdletBinding()]
param(
    [string]$Distribution = 'FinAgentFinalV1',
    [switch]$Bootstrap
)

$ErrorActionPreference = 'Stop'
$manager = Join-Path $PSScriptRoot 'manage.py'
$linuxPath = & wsl.exe -d $Distribution -u root -- wslpath -a ($manager.Replace('\', '/'))
if ($LASTEXITCODE -ne 0 -or -not $linuxPath) {
    throw 'Could not resolve the helper manager path inside the selected WSL distro.'
}
$linuxManager = $linuxPath.Trim()
$arguments = @('-d', $Distribution, '-u', 'root', '--', '/usr/bin/python3', $linuxManager, 'start')
if ($Bootstrap) { $arguments += '--bootstrap' }
& wsl.exe @arguments
if ($LASTEXITCODE -ne 0) { throw 'News search helper did not start; inspect its private runtime logs.' }
