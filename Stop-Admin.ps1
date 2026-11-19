[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\admin\Common.ps1')
$adminContext=Get-AdminContext
$adminFrontend=Get-OwnedAdminFrontend $adminContext
if ($adminFrontend) { Stop-Process -Id $adminFrontend.Id -ErrorAction Stop; Remove-Item -LiteralPath (Join-Path $adminContext.Local 'frontend.json') -ErrorAction SilentlyContinue }
Invoke-AdminManager $adminContext 'stop'
Write-Host 'Only the recorded admin website/API were stopped. User website, collector and database were kept.'
