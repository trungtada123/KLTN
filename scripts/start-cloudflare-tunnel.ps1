param(
  [string]$Hostname = "app.trungai.io.vn",
  [string]$TunnelName = "finagent",
  [string]$CloudflaredPath = "",
  [ValidateRange(1, 65535)]
  [int]$FrontendPort = 5173
)

$ErrorActionPreference = "Stop"
$cloudflared = $CloudflaredPath
if ([string]::IsNullOrWhiteSpace($cloudflared)) {
  $defaultCloudflared = Join-Path $env:USERPROFILE "cloudflared\cloudflared.exe"
  if (Test-Path -LiteralPath $defaultCloudflared) {
    $cloudflared = $defaultCloudflared
  } else {
    $command = Get-Command cloudflared -ErrorAction SilentlyContinue
    if ($command) { $cloudflared = $command.Source }
  }
}
$cloudDir = Join-Path $env:USERPROFILE ".cloudflared"
$previousConfigPath = Join-Path $cloudDir "finagent.yml"
$runtimeRoot = Join-Path (Split-Path $PSScriptRoot -Parent) '.runtime'
$configPath = Join-Path $runtimeRoot "cloudflared.yml"
$tunnel = $null
$configureDns = $true
# Daily startup uses the existing tunnel credential without changing account files.
if ($TunnelName -eq "finagent" -and (Test-Path -LiteralPath $previousConfigPath)) {
  $previousConfig = Get-Content -LiteralPath $previousConfigPath -Raw
  $idMatch = [regex]::Match($previousConfig, '(?m)^tunnel:\s*([0-9a-fA-F-]{36})\s*$')
  if ($idMatch.Success -and (Test-Path -LiteralPath (Join-Path $cloudDir "$($idMatch.Groups[1].Value).json"))) {
    $tunnel = [pscustomobject]@{ id = $idMatch.Groups[1].Value }
    $configureDns = $previousConfig -notmatch ('(?m)^\s*- hostname:\s*' + [regex]::Escape($Hostname) + '\s*$')
  }
}

if (-not (Test-Path -LiteralPath $cloudflared)) {
  throw "Khong tim thay cloudflared tai $cloudflared"
}
if (-not $tunnel) {
  if (-not (Test-Path -LiteralPath (Join-Path $cloudDir "cert.pem"))) {
    throw "Cloudflare is not configured. Run cloudflared tunnel login once."
  }
  $tunnelList = & $cloudflared tunnel list --output json
  if ($LASTEXITCODE -ne 0) { throw "Cannot list Cloudflare tunnels. Check network access and login." }
  $tunnel = @($tunnelList | ConvertFrom-Json | Where-Object { $_.name -eq $TunnelName }) | Select-Object -First 1
  if (-not $tunnel) {
    & $cloudflared tunnel create $TunnelName
    if ($LASTEXITCODE -ne 0) { throw "Cannot create Cloudflare tunnel $TunnelName." }
    $tunnelList = & $cloudflared tunnel list --output json
    if ($LASTEXITCODE -ne 0) { throw "Cannot list Cloudflare tunnels after creation." }
    $tunnel = @($tunnelList | ConvertFrom-Json | Where-Object { $_.name -eq $TunnelName }) | Select-Object -First 1
  }
}
if (-not $tunnel -or -not $tunnel.id) { throw "Cannot find Cloudflare tunnel $TunnelName." }

$credentialFile = Join-Path $cloudDir "$($tunnel.id).json"
if (-not (Test-Path -LiteralPath $credentialFile)) { throw "Cloudflare tunnel credential file is missing." }
New-Item -ItemType Directory -Force -Path $runtimeRoot | Out-Null
@"
tunnel: $($tunnel.id)
credentials-file: $credentialFile

ingress:
  - hostname: $Hostname
    service: http://127.0.0.1:$FrontendPort
  - service: http_status:404
"@ | Set-Content -LiteralPath $configPath -Encoding utf8

if ($configureDns) {
  & $cloudflared tunnel route dns $tunnel.id $Hostname
  if ($LASTEXITCODE -ne 0) { throw "Cannot configure DNS for $Hostname." }
}
Write-Host "Astro Fi public URL: https://$Hostname"
Write-Host "Starting Cloudflare Tunnel. Keep this window open."
& $cloudflared tunnel --config $configPath run $tunnel.id

if ($LASTEXITCODE -ne 0) { throw "Cloudflare tunnel exited with code $LASTEXITCODE." }
