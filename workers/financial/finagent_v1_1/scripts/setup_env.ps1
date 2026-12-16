$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Linux = '/mnt/' + $Root.Substring(0,1).ToLowerInvariant() + $Root.Substring(2).Replace('\','/')
$Uv = Join-Path $Root '.runtime_cache\uv_linux\uv'
if (-not (Test-Path -LiteralPath $Uv)) {
    $Original = Join-Path (Split-Path -Parent $Root) 'finagent_final\.runtime_cache\uv_linux\uv'
    if (-not (Test-Path -LiteralPath $Original)) { throw 'Verified uv bootstrap missing; see README.' }
    if ((Get-FileHash -LiteralPath $Original -Algorithm SHA256).Hash.ToLowerInvariant() -ne '0650696de7f403348e9dd617e1f65dc32147c106c40129138017efd8f0f01cc8') { throw 'uv bootstrap hash drift' }
    New-Item -ItemType Directory -Path (Split-Path -Parent $Uv) -Force | Out-Null
    Copy-Item -LiteralPath $Original -Destination $Uv
}
if ((Get-FileHash -LiteralPath $Uv -Algorithm SHA256).Hash.ToLowerInvariant() -ne '0650696de7f403348e9dd617e1f65dc32147c106c40129138017efd8f0f01cc8') { throw 'uv bootstrap hash drift' }
New-Item -ItemType Directory -Path (Join-Path $Root '.runtime_cache\tmp') -Force | Out-Null
$EnvArgs = @("UV_CACHE_DIR=$Linux/.runtime_cache/uv", "UV_PYTHON_INSTALL_DIR=$Linux/.runtime_cache/python", "UV_PYTHON_BIN_DIR=$Linux/.runtime_cache/bin", "TMPDIR=$Linux/.runtime_cache/tmp")
& wsl.exe -d FinAgentFinalV1 --exec /usr/bin/env @EnvArgs "$Linux/.runtime_cache/uv_linux/uv" python install 3.11.14
if ($LASTEXITCODE -ne 0) { throw 'Python bootstrap failed' }
if (-not (Test-Path -LiteralPath (Join-Path $Root '.venv\bin\python'))) {
    & wsl.exe -d FinAgentFinalV1 --exec /usr/bin/env @EnvArgs "$Linux/.runtime_cache/uv_linux/uv" venv --python 3.11.14 "$Linux/.venv"
    if ($LASTEXITCODE -ne 0) { throw 'venv setup failed' }
}
& wsl.exe -d FinAgentFinalV1 --exec /usr/bin/env @EnvArgs "$Linux/.runtime_cache/uv_linux/uv" pip sync --python "$Linux/.venv/bin/python" --require-hashes "$Linux/requirements.lock"
if ($LASTEXITCODE -ne 0) { throw 'Dependency lock installation failed' }
Write-Output 'Isolated v1.1 runtime ready; frozen v1 environment unchanged.'
