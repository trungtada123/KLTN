$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\financial-r2\Common.ps1')
function Get-AdminContext {
    $adminMain = Get-MainR2Context
    [pscustomobject]@{ Repo=$adminMain.Repo; LinuxRepo=$adminMain.LinuxRepo; Distro=$adminMain.Distro; Python=$adminMain.Python; Local=(Join-Path $adminMain.Repo '.runtime\admin-console'); Frontend=(Join-Path $adminMain.Repo 'admin-frontend'); FrontendScript=(Join-Path $adminMain.Repo 'scripts\admin\serve_frontend.mjs') }
}
function Invoke-AdminManager($Context, [string]$Mode) {
    & wsl.exe -d $Context.Distro -u root --cd $Context.LinuxRepo --exec $Context.Python "$($Context.LinuxRepo)/scripts/admin/runtime.py" $Mode
    if ($LASTEXITCODE -ne 0) { throw "Admin API $Mode failed; unrelated services were left alone." }
}
function Get-OwnedAdminFrontend($Context) {
    $adminRecordPath=Join-Path $Context.Local 'frontend.json'
    if (-not (Test-Path -LiteralPath $adminRecordPath)) { return $null }
    $adminRecord=Get-Content -LiteralPath $adminRecordPath -Raw | ConvertFrom-Json
    $adminProcess=Get-Process -Id $adminRecord.pid -ErrorAction SilentlyContinue
    if (-not $adminProcess -or $adminProcess.StartTime.ToUniversalTime().Ticks.ToString() -ne $adminRecord.start_ticks) { return $null }
    $adminDetails=Get-CimInstance Win32_Process -Filter "ProcessId=$($adminRecord.pid)"
    if ($adminDetails.Name -ne 'node.exe' -or -not $adminDetails.CommandLine.Contains($Context.FrontendScript) -or -not $adminDetails.CommandLine.Contains($Context.Frontend)) { return $null }
    return $adminProcess
}
