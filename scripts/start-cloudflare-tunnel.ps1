param(
  [string]$Hostname = "app.trungai.io.vn",
  [string]$TunnelName = "finagent",
  [string]$CloudflaredPath = ""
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
$configPath = Join-Path $cloudDir "finagent.yml"

if (-not (Test-Path -LiteralPath $cloudflared)) {
  throw "Khong tim thay cloudflared tai $cloudflared"
}
if (-not (Test-Path -LiteralPath (Join-Path $cloudDir "cert.pem"))) {
  throw "Chua dang nhap Cloudflare. Chay: cloudflared tunnel login"
}

New-Item -ItemType Directory -Force -Path $cloudDir | Out-Null
$existing = (& $cloudflared tunnel list --output json 2>$null | ConvertFrom-Json)
$tunnel = @($existing | Where-Object { $_.name -eq $TunnelName }) | Select-Object -First 1
if (-not $tunnel) {
  & $cloudflared tunnel create $TunnelName
  $existing = (& $cloudflared tunnel list --output json | ConvertFrom-Json)
  $tunnel = @($existing | Where-Object { $_.name -eq $TunnelName }) | Select-Object -First 1
}
if (-not $tunnel -or -not $tunnel.id) { throw "Khong tao/ tim thay Cloudflare tunnel $TunnelName" }

$credentialFile = Join-Path $cloudDir "$($tunnel.id).json"
@"
tunnel: $($tunnel.id)
credentials-file: $credentialFile

ingress:
  - hostname: $Hostname
    service: http://127.0.0.1:5173
  - service: http_status:404
"@ | Set-Content -LiteralPath $configPath -Encoding utf8

& $cloudflared tunnel route dns $TunnelName $Hostname
Write-Host "FinAgent public URL: https://$Hostname"
Write-Host "Starting Cloudflare Tunnel. Keep this window open."
& $cloudflared tunnel --config $configPath run $TunnelName
