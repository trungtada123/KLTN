[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'scripts\admin\Common.ps1')
$adminContext=Get-AdminContext
$adminFrontend=Get-OwnedAdminFrontend $adminContext
foreach ($adminListener in @(Get-NetTCPConnection -LocalPort 5174 -State Listen -ErrorAction SilentlyContinue)) {
    if (-not $adminFrontend -or $adminFrontend.Id -ne $adminListener.OwningProcess) { throw 'Port 5174 belongs to another application; nothing was stopped.' }
}
& wsl.exe -d $adminContext.Distro -u root --exec $adminContext.Python "$($adminContext.LinuxRepo)/scripts/market-etl/setup.py" --repo $adminContext.LinuxRepo --distro $adminContext.Distro --start-database
if ($LASTEXITCODE -ne 0) { throw 'Could not start the configured database.' }
& (Join-Path $PSScriptRoot 'scripts\market-etl\Migrate.ps1')
$adminInitial=Invoke-AdminManager $adminContext 'status' | ConvertFrom-Json
$adminStartedApi=$false
$adminStartedWeb=$false
try {
    Invoke-AdminManager $adminContext 'start'
    $adminStartedApi=-not $adminInitial.owned_backend_running
    if (-not $adminFrontend) {
        $adminNode=(Get-Command node.exe -ErrorAction Stop).Source
        New-Item -ItemType Directory -Force -Path $adminContext.Local | Out-Null
        $adminArguments=@($adminContext.FrontendScript,$adminContext.Frontend,(Join-Path $adminContext.Local 'vite-cache')) | ForEach-Object { '"' + $_ + '"' }
        $adminFrontend=Start-Process -FilePath $adminNode -ArgumentList $adminArguments -WorkingDirectory $adminContext.Frontend -WindowStyle Hidden -RedirectStandardOutput (Join-Path $adminContext.Local 'frontend.stdout.log') -RedirectStandardError (Join-Path $adminContext.Local 'frontend.stderr.log') -PassThru
        $adminStartedWeb=$true
        @{pid=$adminFrontend.Id;start_ticks=$adminFrontend.StartTime.ToUniversalTime().Ticks.ToString();repo=$adminContext.Repo} | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $adminContext.Local 'frontend.json') -Encoding UTF8
    }
    $adminReady=$false
    for ($adminAttempt=0;$adminAttempt -lt 40;$adminAttempt++) {
        $adminFrontend.Refresh()
        if ($adminFrontend.HasExited) { throw 'Admin website exited; inspect its local stderr log. Run Setup.ps1 to install workspace dependencies.' }
        try { $adminResponse=Invoke-WebRequest http://127.0.0.1:5174/api/v1/admin/access -UseBasicParsing -TimeoutSec 2; if ($adminResponse.StatusCode -eq 200) { $adminReady=$true;break } } catch { }
        Start-Sleep -Milliseconds 500
    }
    if (-not $adminReady) { throw 'Admin website proxy did not become ready.' }
} catch {
    $adminStartupError=$_
    if ($adminStartedWeb) { $adminOwned=Get-OwnedAdminFrontend $adminContext; if ($adminOwned) { Stop-Process -Id $adminOwned.Id } }
    if ($adminStartedApi) { Invoke-AdminManager $adminContext 'stop' | Out-Null }
    throw $adminStartupError
}
Write-Host 'Independent admin website: http://127.0.0.1:5174'
Write-Host 'Admin API: http://127.0.0.1:8001 (no user APIs or collector)'
