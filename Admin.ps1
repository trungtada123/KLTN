[CmdletBinding()]
param(
    [string]$Username = 'operator',
    [switch]$Local,
    [string]$Origin = '',
    [switch]$Disable
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\financial-r2\Common.ps1')
$adminContext = Get-MainR2Context
$adminArguments = @("$($adminContext.LinuxRepo)/scripts/admin/manage.py", '--username', $Username)
if ($Local) { $adminArguments += '--local' }
if ($Origin) { $adminArguments += @('--origin', $Origin) }
if ($Disable) { $adminArguments += '--disable' }
& wsl.exe -d $adminContext.Distro -u root --cd $adminContext.LinuxRepo --exec $adminContext.Python @adminArguments
if ($LASTEXITCODE -ne 0) { throw 'Admin setup did not complete. See the message above; do not share passwords or .env.' }
