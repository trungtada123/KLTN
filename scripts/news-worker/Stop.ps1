[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\financial-r2\Common.ps1')
$workerContext = Get-MainR2Context
& wsl.exe -d $workerContext.Distro -u root -- $workerContext.Python -B "$($workerContext.LinuxRepo)/scripts/news-worker/manage.py" stop
if ($LASTEXITCODE -ne 0) { throw 'RSS worker ownership/stop could not be verified.' }
