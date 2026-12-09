param(
    [Parameter(Mandatory)]
    [string]$WorkDir
)

$ErrorActionPreference = 'Stop'
$revision = '9e49d5e7a648f00e26f2246f4dc28e6b07f8c84a'
$release = 'RELEASE.2025-10-15T17-29-55Z'
$image = "astrofi-bctc-minio-qa:$release-9e49d5e-go1.24.8"
$root = [IO.Path]::GetFullPath($WorkDir)
$source = Join-Path $root 'minio-upstream'
$context = Join-Path $root 'minio-image'
$buildCache = Join-Path $root 'minio-build-cache'

function Invoke-Native {
    param([string]$Command, [string[]]$Arguments)
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Command failed ($LASTEXITCODE)"
    }
}

New-Item -ItemType Directory -Path $root, $context, $buildCache -Force | Out-Null
if (!(Test-Path -LiteralPath $source)) {
    Invoke-Native git @('init', $source)
    Invoke-Native git @('-C', $source, 'remote', 'add', 'origin', 'https://github.com/minio/minio.git')
    Invoke-Native git @('-C', $source, 'fetch', '--depth=1', 'origin', "refs/tags/$release")
    Invoke-Native git @('-C', $source, 'checkout', '--detach', 'FETCH_HEAD')
}
if ((Invoke-Native git @('-C', $source, 'rev-parse', 'HEAD')) -ne $revision) {
    throw 'Unexpected MinIO source revision'
}
if (Invoke-Native git @('-C', $source, 'status', '--porcelain')) {
    throw 'MinIO source checkout has local changes'
}

# Keep toolchain, modules, and intermediates under WorkDir.
$buildTmp = Join-Path $buildCache 'tmp'
New-Item -ItemType Directory -Path $buildTmp -Force | Out-Null
$settings = @{
    GOTOOLCHAIN = 'go1.24.8'
    GOPATH = (Join-Path $buildCache 'gopath')
    GOMODCACHE = (Join-Path $buildCache 'modules')
    GOCACHE = (Join-Path $buildCache 'build')
    GOOS = 'linux'
    GOARCH = 'amd64'
    CGO_ENABLED = '0'
    TEMP = $buildTmp
    TMP = $buildTmp
}
$saved = @{}
foreach ($name in $settings.Keys) {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
    [Environment]::SetEnvironmentVariable($name, $settings[$name])
}
Push-Location $source
try {
    Invoke-Native go @('version')
    $flags = '-s -w -X github.com/minio/minio/cmd.Version=2025-10-15T17:29:55Z'
    $flags += " -X github.com/minio/minio/cmd.ReleaseTag=$release"
    $flags += " -X github.com/minio/minio/cmd.CommitID=$revision"
    $flags += ' -X github.com/minio/minio/cmd.ShortCommitID=9e49d5e7a648'
    $flags += ' -X github.com/minio/minio/cmd.CopyrightYear=2025'
    Invoke-Native go @('build', '-p', '4', '-mod=readonly', '-buildvcs=false', '-tags', 'kqueue',
        '-trimpath', '-ldflags', $flags, '-o', (Join-Path $context 'minio'), '.')
}
finally {
    Pop-Location
    foreach ($name in $saved.Keys) {
        [Environment]::SetEnvironmentVariable($name, $saved[$name])
    }
}

Copy-Item -LiteralPath (Join-Path $source 'LICENSE') -Destination $context
Invoke-Native docker @('build', '--platform', 'linux/amd64', '-f',
    (Join-Path $PSScriptRoot 'minio-qa.Dockerfile'), '-t', $image, $context)
$info = [ordered]@{
    source = 'https://github.com/minio/minio'
    revision = $revision
    release = $release
    toolchain = 'go1.24.8'
    platform = 'linux/amd64'
    binary_sha256 = (Get-FileHash -LiteralPath (Join-Path $context 'minio') -Algorithm SHA256).Hash.ToLowerInvariant()
    image = $image
    image_id = (Invoke-Native docker @('image', 'inspect', '--format', '{{.Id}}', $image))
}
$info | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $root 'minio-image-receipt.json') -Encoding utf8
$info
