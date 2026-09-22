[CmdletBinding()]
param(
  [int]$BackendPort = 8000,
  [int]$FrontendPort = 5173,
  [string]$Hostname = "app.trungai.io.vn",
  [switch]$SkipTunnel,
  [switch]$SkipDataWarmup,
  [switch]$NoWait
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$backendRoot = Join-Path $repoRoot "backend"
$python = Join-Path $backendRoot ".venv\Scripts\python.exe"
$tunnelScript = Join-Path $PSScriptRoot "start-cloudflare-tunnel.ps1"
$cloudflared = Join-Path $env:USERPROFILE "cloudflared\cloudflared.exe"

function Fail([string]$Message) {
  Write-Host "[ERROR] $Message" -ForegroundColor Red
  exit 1
}

function Test-Http([string]$Url, [int]$TimeoutSeconds = 2) {
  try {
    $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSeconds
    return $response.StatusCode -ge 200 -and $response.StatusCode -lt 500
  } catch {
    return $false
  }
}

function Get-Listener([int]$Port) {
  return Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
    Select-Object -First 1
}

function Wait-Http([string]$Url, [string]$Label, [int]$Attempts = 30) {
  for ($i = 1; $i -le $Attempts; $i++) {
    if (Test-Http $Url) {
      Write-Host "[OK] ${Label}: $Url" -ForegroundColor Green
      return
    }
    Start-Sleep -Seconds 1
  }
  Fail "$Label khong phan hoi sau $Attempts giay: $Url"
}

function Get-Json([string]$Url, [hashtable]$Headers = @{}, [int]$TimeoutSeconds = 10) {
  try {
    return Invoke-RestMethod -Uri $Url -Headers $Headers -UseBasicParsing -TimeoutSec $TimeoutSeconds
  } catch {
    Fail "Khong doc duoc ${Url}: $($_.Exception.Message)"
  }
}

function Post-Json([string]$Url, [hashtable]$Headers = @{}, [int]$TimeoutSeconds = 10) {
  try {
    return Invoke-RestMethod -Uri $Url -Method Post -Headers $Headers -ContentType "application/json" -Body "{}" -UseBasicParsing -TimeoutSec $TimeoutSeconds
  } catch {
    return $null
  }
}

Write-Host "FinAgent startup" -ForegroundColor Cyan
Write-Host "Root: $repoRoot"

if (-not (Test-Path -LiteralPath $python)) {
  Fail "Khong tim thay Python virtualenv: $python"
}
if (-not (Test-Path -LiteralPath $tunnelScript)) {
  Fail "Khong tim thay script Cloudflare: $tunnelScript"
}

$node = Get-Command node -ErrorAction SilentlyContinue
$pnpm = Get-Command pnpm -ErrorAction SilentlyContinue
if (-not $node) { Fail "Node.js chua co trong PATH. Kiem tra bang: node --version" }
if (-not $pnpm) { Fail "pnpm chua co trong PATH. Kiem tra bang: pnpm --version" }
if (-not (Test-Path -LiteralPath $cloudflared)) {
  if (Get-Command cloudflared -ErrorAction SilentlyContinue) {
    $cloudflared = (Get-Command cloudflared).Source
  } else {
    Fail "Khong tim thay cloudflared tai $cloudflared"
  }
}

Write-Host "[OK] Node $(& $node.Source --version) | pnpm $(& $pnpm.Source --version) | Python $(& $python --version 2>&1)"
Write-Host "[OK] cloudflared: $cloudflared"

$backendHealth = "http://127.0.0.1:$BackendPort/api/v1/health"
$frontendUrl = "http://127.0.0.1:$FrontendPort/"
$existingBackend = Get-Listener $BackendPort
if ($existingBackend) {
  if (Test-Http $backendHealth) {
    Write-Host "[OK] Backend dang chay (PID $($existingBackend.OwningProcess)); tai su dung." -ForegroundColor Green
  } else {
    Fail "Cong $BackendPort dang bi PID $($existingBackend.OwningProcess) su dung nhung backend khong tra health. Khong khoi dong them de tranh loi 10048."
  }
} else {
  Write-Host "Starting backend..."
  Start-Process -FilePath "powershell.exe" -WorkingDirectory $backendRoot -ArgumentList @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit", "-Command",
    "& '$python' -m uvicorn app.main:app --host 0.0.0.0 --port $BackendPort"
  ) | Out-Null
  Wait-Http $backendHealth "Backend health"
}

if (-not $SkipDataWarmup) {
  $userHeaders = @{ "X-User-ID" = "demo-user" }
  $liveStatusUrl = "http://127.0.0.1:$BackendPort/api/v1/connections/ssi/live-status"
  $liveStatus = Get-Json $liveStatusUrl $userHeaders
  if (-not $liveStatus.ready_for_fcdata) {
    Fail "SSI FCData chua san sang. Kiem tra SSI_LIVE_ENABLED, credentials va mapping truoc khi chay app."
  }
  Write-Host "Warming SSI FCData live session and market quotes..."
  $session = $null
  for ($attempt = 1; $attempt -le 3 -and -not $session; $attempt++) {
    $session = Post-Json "http://127.0.0.1:$BackendPort/api/v1/connections/ssi/fcdata/sessions" $userHeaders 20
    if (-not $session -and $attempt -lt 3) {
      Write-Host "[WARN] SSI session attempt $attempt failed; retrying..." -ForegroundColor Yellow
      Start-Sleep -Seconds 2
    }
  }
  if (-not $session.session_id) {
    Fail "SSI FCData khong tao duoc session live. Khong tiep tuc voi du lieu fixture."
  }
  $quotesUrl = "http://127.0.0.1:$BackendPort/api/v1/market/ssi/quotes?session_id=$([uri]::EscapeDataString($session.session_id))"
  $quotes = Get-Json $quotesUrl $userHeaders 90
  if (-not $quotes.items -or @($quotes.items).Count -eq 0) {
    Fail "SSI FCData khong tra ve quote live. Khong tiep tuc voi du lieu fixture."
  }
  Write-Host "[OK] SSI live data: $(@($quotes.items).Count) symbols; as_of $($quotes.as_of)" -ForegroundColor Green
} else {
  Write-Host "[WARN] Bo qua SSI data warmup (-SkipDataWarmup)." -ForegroundColor Yellow
}

$existingFrontend = Get-Listener $FrontendPort
if ($existingFrontend) {
  if (Test-Http $frontendUrl) {
    Write-Host "[OK] Frontend dang chay (PID $($existingFrontend.OwningProcess)); tai su dung." -ForegroundColor Green
  } else {
    Fail "Cong $FrontendPort dang bi PID $($existingFrontend.OwningProcess) su dung nhung frontend khong phan hoi. Khong khoi dong them."
  }
} else {
  Write-Host "Starting frontend..."
  Start-Process -FilePath "powershell.exe" -WorkingDirectory $repoRoot -ArgumentList @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit", "-Command",
    "& '$($pnpm.Source)' --dir frontend dev --host 0.0.0.0 --port $FrontendPort"
  ) | Out-Null
  Wait-Http $frontendUrl "Frontend local"
}

if (-not $SkipTunnel) {
  $cert = Join-Path $env:USERPROFILE ".cloudflared\cert.pem"
  if (-not (Test-Path -LiteralPath $cert)) {
    Fail "Cloudflare chua dang nhap. Chay mot lan: & '$cloudflared' tunnel login"
  }

  $tunnelRunning = Get-Process cloudflared -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq $cloudflared } |
    Select-Object -First 1
  if ($tunnelRunning) {
    Write-Host "[OK] Cloudflare Tunnel dang chay (PID $($tunnelRunning.Id)); tai su dung." -ForegroundColor Green
  } else {
    Write-Host "Starting Cloudflare Tunnel..."
    Start-Process -FilePath "powershell.exe" -WorkingDirectory $repoRoot -ArgumentList @(
      "-NoProfile", "-ExecutionPolicy", "Bypass", "-NoExit", "-File", $tunnelScript,
      "-Hostname", $Hostname, "-CloudflaredPath", $cloudflared
    ) | Out-Null
  }
}

Write-Host ""
Write-Host "Local URL:  $frontendUrl" -ForegroundColor Cyan
if ($SkipTunnel) {
  Write-Host "Public URL: skipped (-SkipTunnel)" -ForegroundColor Yellow
} else {
  Write-Host "Public URL: https://$Hostname" -ForegroundColor Cyan
  if (-not $NoWait) {
    Wait-Http "https://$Hostname/" "Cloudflare public URL" 45
  }
}
Write-Host "Backend health: $backendHealth" -ForegroundColor DarkCyan
Write-Host "Keep the opened process windows running while using FinAgent."
