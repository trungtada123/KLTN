param([string]$Python = "3.11")
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$BackendPath = Join-Path $Root 'configs\runtime_backend.json'
if (Test-Path -LiteralPath $BackendPath) {
    $Backend = Get-Content -LiteralPath $BackendPath -Raw | ConvertFrom-Json
    if ($Backend.backend -eq 'wsl') {
        & (Join-Path $PSScriptRoot 'bootstrap_wsl.ps1')
        if (-not (Test-Path -LiteralPath (Join-Path $Root '.runtime_cache\uv_linux\uv'))) {
            & py.exe -3.11 (Join-Path $PSScriptRoot 'prepare_linux_uv.py')
            if ($LASTEXITCODE -ne 0) { throw 'Official isolated Linux uv bootstrap fail.' }
        }
        & wsl.exe -d $Backend.distribution --exec /usr/bin/python3 ($Backend.linux_project_root + '/scripts/linux_runtime_setup.py')
        if ($LASTEXITCODE -ne 0) { throw 'Isolated Linux setup fail.' }
        return
    }
}
$Cache = Join-Path $Root '.runtime_cache'
New-Item -ItemType Directory -Path $Cache -Force | Out-Null
$env:UV_CACHE_DIR = Join-Path $Cache 'uv'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $Cache 'python'
$env:PIP_CACHE_DIR = Join-Path $Cache 'pip'
$env:PYTHONDONTWRITEBYTECODE = '1'
$Uv = Get-Command uv -ErrorAction Stop
$Environment = Join-Path $Root '.venv'
if (-not (Test-Path -LiteralPath $Environment)) {
    & $Uv.Source venv --python $Python $Environment
    if ($LASTEXITCODE -ne 0) { throw 'Không tạo được isolated Python environment.' }
}
$Exe = Join-Path $Environment 'Scripts\python.exe'
& $Exe -c 'import sys; assert sys.version_info[:2] == (3,11)'
if ($LASTEXITCODE -ne 0) { throw 'Runtime phải là Python 3.11.' }
& $Uv.Source pip sync --python $Exe --require-hashes (Join-Path $Root 'requirements.lock')
if ($LASTEXITCODE -ne 0) { throw 'Dependency lock install fail; không đổi thuật toán.' }
& $Uv.Source pip install --python $Exe --no-deps --no-build-isolation -e $Root
if ($LASTEXITCODE -ne 0) { throw 'Package install fail.' }
& $Exe -m finagent environment --output (Join-Path $Root 'runs\environment.json')
if ($LASTEXITCODE -ne 0) { throw 'Environment capability check fail.' }
