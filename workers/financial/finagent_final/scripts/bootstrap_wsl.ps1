$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Cache = Join-Path $Root '.runtime_cache'
$Distro = 'FinAgentFinalV1'
$Install = [IO.Path]::GetFullPath((Join-Path $Cache 'wsl_distro'))
if (-not $Install.StartsWith($Root + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) { throw 'Unsafe isolated distro path.' }
$Names = (& wsl.exe --list --quiet) -replace "`0", ''
if ($Names -contains $Distro) {
    $Registration = Get-ChildItem 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss' | ForEach-Object { Get-ItemProperty $_.PSPath } | Where-Object { $_.DistributionName -eq $Distro }
    $BasePath = if ($Registration) { $Registration.BasePath -replace '^\\\\\?\\', '' } else { '' }
    if (-not $Registration -or [IO.Path]::GetFullPath($BasePath.TrimEnd('\')) -ne $Install) { throw 'Existing named distro is not owned by this runtime; STOP.' }
} else {
    New-Item -ItemType Directory -Path $Cache -Force | Out-Null
    $Image = Join-Path $Cache 'ubuntu-noble-wsl-amd64-24.04lts.rootfs.tar.gz'
    $Expected = '2a790896740b14d637dbdc583cce1ba081ac53b9e9cdb46dc09a2f73abbd9934'
    if (-not (Test-Path -LiteralPath $Image)) {
        & curl.exe -L --fail --output $Image 'https://cloud-images.ubuntu.com/wsl/releases/noble/current/ubuntu-noble-wsl-amd64-24.04lts.rootfs.tar.gz'
        if ($LASTEXITCODE -ne 0) { throw 'Official Ubuntu rootfs download failed; do not use an unverified image.' }
    }
    if ((Get-FileHash -LiteralPath $Image -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Expected) { throw 'Official rootfs hash mismatch; STOP.' }
    if (Test-Path -LiteralPath $Install) { throw 'Unregistered install directory already exists; do not overwrite.' }
    & wsl.exe --import $Distro $Install $Image --version 2
    if ($LASTEXITCODE -ne 0) { throw 'Isolated WSL import failed.' }
}
& wsl.exe -d $Distro --exec /usr/bin/python3 -c 'import sys,platform; print(sys.version); print(platform.platform())'
if ($LASTEXITCODE -ne 0) { throw 'Isolated WSL boot failure.' }
