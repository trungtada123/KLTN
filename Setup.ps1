[CmdletBinding()]
param([string]$Distro = 'Ubuntu')
$ErrorActionPreference = 'Stop'
$taskRepo = $PSScriptRoot
$taskNode = Get-Command node.exe -ErrorAction SilentlyContinue
$taskPnpm = Get-Command pnpm.cmd -ErrorAction SilentlyContinue
if (-not $taskNode -or -not $taskPnpm) { throw 'Install Node.js >=24 and pnpm 11, then rerun Setup.ps1.' }
$taskNodeVersion = (& $taskNode.Source --version).Trim()
if ($LASTEXITCODE -ne 0 -or ([Version]$taskNodeVersion.TrimStart('v')).Major -lt 24) { throw 'Node.js >=24 is required.' }
$taskPnpmVersion = (& $taskPnpm.Source --version | Select-Object -Last 1).Trim()
if ($LASTEXITCODE -ne 0 -or $taskPnpmVersion.Split('.')[0] -ne '11') { throw 'Use pnpm 11 for this lockfile.' }
if (-not $PSBoundParameters.ContainsKey('Distro')) {
    $taskMachinePath = Join-Path $taskRepo 'scripts\financial-r2\local\machine.json'
    if (Test-Path -LiteralPath $taskMachinePath) {
        $Distro = (Get-Content -LiteralPath $taskMachinePath -Raw | ConvertFrom-Json).distro
    }
}
& wsl.exe -d $Distro --exec true
if ($LASTEXITCODE -ne 0) { throw "Install WSL Ubuntu first: wsl --install -d $Distro. Then rerun Setup.ps1." }
& wsl.exe -d $Distro -u root --exec sh -c 'command -v python3' > $null
if ($LASTEXITCODE -ne 0) {
    & wsl.exe -d $Distro -u root --exec apt-get update
    if ($LASTEXITCODE -ne 0) { throw 'Cannot prepare Python in WSL; check network/package sources.' }
    & wsl.exe -d $Distro -u root --exec apt-get install -y python3 python3-venv
    if ($LASTEXITCODE -ne 0) { throw 'Python installation in WSL failed.' }
}
$taskLinuxRepo = @(& wsl.exe -d $Distro --exec wslpath -a -u $taskRepo.Replace('\','/'))[-1].Trim()
& wsl.exe -d $Distro -u root --exec python3 "$taskLinuxRepo/scripts/market-etl/setup.py" --repo $taskLinuxRepo --distro $Distro
if ($LASTEXITCODE -ne 0) { throw 'Backend setup failed; existing configuration was preserved.' }
Push-Location $taskRepo
try {
    & $taskPnpm.Source install --frozen-lockfile
    if ($LASTEXITCODE -ne 0) { throw 'Locked frontend dependency installation failed.' }
} finally { Pop-Location }
Write-Host 'Setup complete. Configure SSI_FCDATA_API_KEY and SSI_FCDATA_API_SECRET in .env, then run .\Start.ps1 -DisableFinancialReports for Market, or configure the financial worker before enabling it.'
