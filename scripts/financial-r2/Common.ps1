$ErrorActionPreference = 'Stop'

function Get-MainR2Context {
    $taskRepo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
    $taskLocal = Join-Path $PSScriptRoot 'local'
    $taskConfig = Join-Path $taskLocal 'machine.json'
    if (-not (Test-Path -LiteralPath $taskConfig -PathType Leaf)) {
        throw 'Create scripts/financial-r2/local/machine.json from machine.example.json first.'
    }
    $taskSettings = Get-Content -LiteralPath $taskConfig -Raw | ConvertFrom-Json
    $taskDistro = $taskSettings.distro
    $taskPython = $taskSettings.host_python
    $taskFrontendPort = if ($taskSettings.PSObject.Properties['frontend_port']) { $taskSettings.frontend_port } else { 5173 }
    $taskBackendPort = if ($taskSettings.PSObject.Properties['backend_port']) { $taskSettings.backend_port } else { 8000 }
    foreach ($taskPort in @($taskFrontendPort, $taskBackendPort)) {
        if (($taskPort -isnot [int] -and $taskPort -isnot [long]) -or $taskPort -lt 1024 -or $taskPort -gt 65535) {
            throw 'Set frontend_port and backend_port to integers between 1024 and 65535 in machine.json.'
        }
    }
    if ($taskFrontendPort -eq $taskBackendPort) { throw 'Use different ports for the frontend and backend.' }
    if ($taskDistro -isnot [string] -or [string]::IsNullOrWhiteSpace($taskDistro) -or $taskPython -isnot [string] -or -not $taskPython.StartsWith('/')) {
        throw 'Set distro and an absolute Linux host_python path in machine.json.'
    }
    $taskLinuxRepo = @(& wsl.exe -d $taskDistro --exec wslpath -a -u $taskRepo.Replace('\','/'))
    if ($LASTEXITCODE -ne 0 -or -not $taskLinuxRepo.Count) { throw 'Cannot resolve main source in WSL.' }
    $taskLinuxRuntime = @(& wsl.exe -d $taskDistro --exec wslpath -a -u $PSScriptRoot.Replace('\','/'))
    if ($LASTEXITCODE -ne 0 -or -not $taskLinuxRuntime.Count) { throw 'Cannot resolve runtime source in WSL.' }
    [pscustomobject]@{
        Repo = $taskRepo; LinuxRepo = $taskLinuxRepo[-1].Trim(); LinuxRuntime = $taskLinuxRuntime[-1].Trim()
        Distro = $taskDistro; Python = $taskPython; Local = $taskLocal
        FrontendPort = $taskFrontendPort; BackendPort = $taskBackendPort
        Frontend = Join-Path $taskRepo 'frontend'
        FrontendScript = Join-Path $PSScriptRoot 'serve_frontend.mjs'
    }
}

function Invoke-MainR2Manager($Context, [string]$Mode, [bool]$Financial = $true) {
    & wsl.exe -d $Context.Distro --exec $Context.Python -B "$($Context.LinuxRuntime)/manage.py" $Mode --repo $Context.LinuxRepo --financial $Financial.ToString().ToLowerInvariant()
    if ($LASTEXITCODE -ne 0) { throw "Main backend $Mode failed. No unrelated process was stopped." }
}

function Get-OwnedMainR2Frontend($Context) {
    $taskRecordPath = Join-Path $Context.Local 'frontend.json'
    if (-not (Test-Path -LiteralPath $taskRecordPath)) { return $null }
    $taskRecord = Get-Content -LiteralPath $taskRecordPath -Raw | ConvertFrom-Json
    $taskProcess = Get-Process -Id $taskRecord.pid -ErrorAction SilentlyContinue
    if (-not $taskProcess -or $taskProcess.StartTime.ToUniversalTime().Ticks.ToString() -ne $taskRecord.start_ticks) { return $null }
    $taskDetails = Get-CimInstance Win32_Process -Filter "ProcessId=$($taskRecord.pid)"
    if ($taskDetails.Name -ne 'node.exe' -or -not $taskDetails.CommandLine.Contains($Context.FrontendScript) -or -not $taskDetails.CommandLine.Contains($Context.Frontend)) { return $null }
    return $taskProcess
}
