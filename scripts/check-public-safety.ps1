[CmdletBinding()]
param(
  [string]$Hostname = "app.trungai.io.vn",
  [int]$BackendPort = 8000,
  [int]$FrontendPort = 5173
)

$ErrorActionPreference = "Stop"

function Assert-Http([string]$Url, [string]$Label, [switch]$RequireCloudflare) {
  try {
    $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 15
  } catch {
    throw "$Label khong truy cap duoc: $Url ($($_.Exception.Message))"
  }
  if ($response.StatusCode -lt 200 -or $response.StatusCode -ge 400) {
    throw "$Label tra ve HTTP $($response.StatusCode): $Url"
  }
  if ($RequireCloudflare -and -not $response.Headers["CF-Ray"]) {
    throw "$Label khong co CF-Ray; kiem tra Cloudflare Tunnel/DNS proxy: $Url"
  }
  if ($Url.TrimEnd('/').EndsWith('/api/v1/health')) {
    try { $health = $response.Content | ConvertFrom-Json } catch { throw "$Label did not return health JSON." }
    if ($health.status -ne 'ok') { throw "$Label is not healthy." }
  }
  Write-Host "[OK] $Label -> HTTP $($response.StatusCode)" -ForegroundColor Green
}

Assert-Http "http://127.0.0.1:$BackendPort/api/v1/health" "Backend health"
Assert-Http "http://127.0.0.1:$FrontendPort/" "Frontend local"
Assert-Http "http://127.0.0.1:$FrontendPort/api/v1/health" "Frontend API proxy"
Assert-Http "https://$Hostname/api/v1/health" "HTTPS API proxy" -RequireCloudflare
Assert-Http "https://$Hostname/" "HTTPS domain" -RequireCloudflare
Write-Host "Public safety check passed: https://$Hostname" -ForegroundColor Cyan
