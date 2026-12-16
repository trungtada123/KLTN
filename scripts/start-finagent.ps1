[CmdletBinding()]
param(
  [ValidateRange(1, 65535)]
  [int]$BackendPort = 8000,
  [ValidateRange(1, 65535)]
  [int]$FrontendPort = 5173,
  [string]$Hostname = "app.trungai.io.vn",
  [switch]$SkipTunnel,
  [switch]$SkipDataWarmup,
  [switch]$RestartBackend,
  [switch]$NoWait
)

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$backendRoot = Join-Path $repoRoot "backend"
$python = Join-Path $backendRoot ".venv\Scripts\python.exe"
$tunnelScript = Join-Path $PSScriptRoot "start-cloudflare-tunnel.ps1"
$cloudflared = Join-Path $env:USERPROFILE "cloudflared\cloudflared.exe"
$env:PYTHONPATH = $backendRoot
$env:PYTHONIOENCODING = "utf-8"
$runtimeRoot = Join-Path $repoRoot ".runtime"
New-Item -ItemType Directory -Path $runtimeRoot -Force | Out-Null
$env:FINAGENT_BACKEND_URL = "http://127.0.0.1:$BackendPort"
$env:API_PORT = "$BackendPort"
if (-not $env:PGCONNECT_TIMEOUT) { $env:PGCONNECT_TIMEOUT = '5' }
$startedProcesses = @{}

function Fail([string]$Message) {
  Write-Host "[ERROR] $Message" -ForegroundColor Red
  throw $Message
}

function Test-Http([string]$Url, [int]$TimeoutSeconds = 2) {
  try {
    $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSeconds
    if ($response.StatusCode -lt 200 -or $response.StatusCode -ge 300) { return $false }
    if ($Url.TrimEnd('/').EndsWith('/api/v1/health')) {
      return ($response.Content | ConvertFrom-Json).status -eq 'ok'
    }
    return $true
  } catch {
    $cause = $_.Exception
    while ($null -ne $cause) {
      if ($cause -is [System.Net.Sockets.SocketException] -and $cause.NativeErrorCode -eq 10013) {
        Fail "Windows denied network access (WinError 10013) to $Url. This session cannot start or verify the stack; use a terminal with network and Docker access."
      }
      $cause = $cause.InnerException
    }
    return $false
  }
}

function Get-Listener([int]$Port) {
  return Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue |
    Select-Object -First 1
}

function Stop-ManagedBackend([int]$ListenerId) {
  $pidPath = Join-Path $runtimeRoot 'launch-api.pid'
  $launcherId = 0
  if (-not (Test-Path -LiteralPath $pidPath) -or
      -not [int]::TryParse((Get-Content -LiteralPath $pidPath -Raw).Trim(), [ref]$launcherId)) { return $false }

  $listener = Get-CimInstance Win32_Process -Filter "ProcessId=$ListenerId" -ErrorAction SilentlyContinue
  $launcher = Get-CimInstance Win32_Process -Filter "ProcessId=$launcherId" -ErrorAction SilentlyContinue
  $apiCommand = '(?:^|\s)-m\s+uvicorn\s+app\.main:app\s+.*--port\s+' + $BackendPort + '(?:\s|$)'
  if (-not $listener -or -not $launcher -or $launcher.ExecutablePath -ne $python -or
      $listener.CommandLine -notmatch $apiCommand -or $launcher.CommandLine -notmatch $apiCommand -or
      ($ListenerId -ne $launcherId -and $listener.ParentProcessId -ne $launcherId)) { return $false }

  Write-Host "[WARN] Restarting Astro Fi backend (PID $ListenerId)." -ForegroundColor Yellow
  Stop-Process -Id $ListenerId -Force -ErrorAction Stop
  for ($attempt = 0; $attempt -lt 20; $attempt++) {
    if (-not (Get-Listener $BackendPort)) { return $true }
    Start-Sleep -Milliseconds 250
  }
  return $false
}

function Wait-Http([string]$Url, [string]$Label, [int]$Attempts = 30) {
  for ($i = 1; $i -le $Attempts; $i++) {
    if ($startedProcesses.ContainsKey($Label)) {
      $process = $startedProcesses[$Label]
      $process.Refresh()
      if ($process.HasExited) {
        Fail "$Label exited (code $($process.ExitCode)). See $runtimeRoot for startup logs."
      }
    }
    if (Test-Http $Url) {
      Write-Host "[OK] ${Label}: $Url" -ForegroundColor Green
      return
    }
    Start-Sleep -Seconds 1
  }
  Fail "$Label did not respond: $Url. See $runtimeRoot for startup logs."
}

function Start-ServiceProcess([string]$Name, [string]$Executable, [string[]]$ProcessArgs, [string]$WorkingDirectory) {
  $process = Start-Process -FilePath $Executable -ArgumentList $ProcessArgs -WorkingDirectory $WorkingDirectory -WindowStyle Hidden -RedirectStandardOutput (Join-Path $runtimeRoot "startup-$Name.stdout.log") -RedirectStandardError (Join-Path $runtimeRoot "startup-$Name.stderr.log") -PassThru
  $process.Id | Set-Content -LiteralPath (Join-Path $runtimeRoot "launch-$Name.pid")
  return $process
}

function Get-Json([string]$Url, [hashtable]$Headers = @{}, [int]$TimeoutSeconds = 10) {
  try {
    return Invoke-RestMethod -Uri $Url -Headers $Headers -UseBasicParsing -TimeoutSec $TimeoutSeconds
  } catch {
    Write-Host "[WARN] Khong doc duoc ${Url}: $($_.Exception.Message)" -ForegroundColor Yellow
    return $null
  }
}

function Post-Json([string]$Url, [hashtable]$Headers = @{}, [int]$TimeoutSeconds = 10) {
  try {
    return Invoke-RestMethod -Uri $Url -Method Post -Headers $Headers -ContentType "application/json" -Body "{}" -UseBasicParsing -TimeoutSec $TimeoutSeconds
  } catch {
    return $null
  }
}

Write-Host "Astro Fi startup" -ForegroundColor Cyan
Write-Host "Root: $repoRoot"

if (-not (Test-Path -LiteralPath $python)) {
  Fail "Khong tim thay Python virtualenv: $python"
}
if (-not $SkipTunnel -and -not (Test-Path -LiteralPath $tunnelScript)) {
  Fail "Khong tim thay script Cloudflare: $tunnelScript"
}

$node = Get-Command node -ErrorAction SilentlyContinue
if (-not $node) { Fail "Node.js chua co trong PATH. Kiem tra bang: node --version" }
$vite = Join-Path $repoRoot 'frontend\node_modules\vite\bin\vite.js'
if (-not (Test-Path -LiteralPath $vite)) {
  $vite = Join-Path $repoRoot 'node_modules\vite\bin\vite.js'
}
if (-not (Test-Path -LiteralPath $vite)) { Fail "Vite missing. Install workspace dependencies with pnpm install." }
if (-not $SkipTunnel -and -not (Test-Path -LiteralPath $cloudflared)) {
  if (Get-Command cloudflared -ErrorAction SilentlyContinue) {
    $cloudflared = (Get-Command cloudflared).Source
  } else {
    Fail "Khong tim thay cloudflared tai $cloudflared"
  }
}

Write-Host "[OK] Node $(& $node.Source --version) | Python $(& $python --version 2>&1)"
if (-not $SkipTunnel) { Write-Host "[OK] cloudflared: $cloudflared" }

$backendHealth = "http://127.0.0.1:$BackendPort/api/v1/health"
$frontendUrl = "http://127.0.0.1:$FrontendPort/"
$backendHealthy = Test-Http $backendHealth
$existingBackend = Get-Listener $BackendPort
if ($backendHealthy -and -not $RestartBackend) {
  Write-Host "[OK] Backend is healthy; reusing existing service." -ForegroundColor Green
} else {
  if ($existingBackend -and -not (Stop-ManagedBackend $existingBackend.OwningProcess)) {
    Fail "Port $BackendPort is occupied by PID $($existingBackend.OwningProcess), and the launcher could not safely restart it."
  }
  Write-Host "Starting backend..."
  $startedProcesses["Backend health"] = Start-ServiceProcess "api" $python @('-u', '-m', 'uvicorn', 'app.main:app', '--host', '0.0.0.0', '--port', "$BackendPort") $backendRoot
  Wait-Http $backendHealth "Backend health"
}

& (Join-Path $PSScriptRoot "start-real-data.ps1")

# Telegram remains optional. The worker reads the current local configuration
# even when a healthy backend is reused; embedded mode belongs to API lifespan.
try {
  & (Join-Path $PSScriptRoot "start-telegram.ps1") -Automatic
} catch {
  Write-Host "[WARN] Telegram did not start. Run scripts/start-telegram.ps1 -CheckOnly to check local configuration." -ForegroundColor Yellow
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
  $startedProcesses["Frontend local"] = Start-ServiceProcess "web" $node.Source @("`"$vite`"", '--configLoader', 'runner', '--host', '0.0.0.0', '--port', "$FrontendPort", '--strictPort') (Join-Path $repoRoot 'frontend')
  Wait-Http $frontendUrl "Frontend local"
}
Wait-Http "${frontendUrl}api/v1/health" "Frontend API proxy"

if (-not $SkipDataWarmup) {
  $userHeaders = @{ "X-User-ID" = "demo-user" }
  $liveStatus = Get-Json "http://127.0.0.1:$BackendPort/api/v1/connections/ssi/live-status" $userHeaders
  if ($null -eq $liveStatus) {
    Write-Host "[WARN] SSI readiness could not be checked. See .runtime logs and /api/v1/ready." -ForegroundColor Yellow
  } elseif (-not $liveStatus.ready_for_fcdata) {
    Write-Host "[WARN] SSI requires FCData credentials. News and the app remain available; no fixture fallback." -ForegroundColor Yellow
  } else {
    $session = Post-Json "http://127.0.0.1:$BackendPort/api/v1/connections/ssi/fcdata/sessions" $userHeaders 20
    if (-not $session.session_id) {
      Write-Host "[WARN] SSI authentication failed; real-data worker will report the failure. No fixture fallback." -ForegroundColor Yellow
    } else {
      try {
        $quotesUrl = "http://127.0.0.1:$BackendPort/api/v1/market/ssi/quotes?session_id=$([uri]::EscapeDataString($session.session_id))"
        $quotes = Invoke-RestMethod -Uri $quotesUrl -Headers $userHeaders -TimeoutSec 45
        Write-Host "[OK] SSI captured quotes: $(@($quotes.items).Count); as_of $($quotes.as_of)" -ForegroundColor Green
      } catch {
        Write-Host "[WARN] SSI quotes are not available yet; no fixture fallback." -ForegroundColor Yellow
      }
    }
  }
} else {
  Write-Host "[WARN] SSI warmup skipped; background workers still run." -ForegroundColor Yellow
}

if (-not $SkipTunnel) {
  $cert = Join-Path $env:USERPROFILE ".cloudflared\cert.pem"
  $existingTunnelConfig = Join-Path $env:USERPROFILE '.cloudflared\finagent.yml'
  if (-not (Test-Path -LiteralPath $cert) -and -not (Test-Path -LiteralPath $existingTunnelConfig)) {
    Fail "Cloudflare is not configured. Run once: & '$cloudflared' tunnel login"
  }

  $tunnelRunning = Get-Process cloudflared -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq $cloudflared } |
    Select-Object -First 1
  if ($tunnelRunning) {
    Write-Host "[OK] Cloudflare Tunnel dang chay (PID $($tunnelRunning.Id)); tai su dung." -ForegroundColor Green
  } else {
    Write-Host "Starting Cloudflare Tunnel..."
    $startedProcesses["Cloudflare public URL"] = Start-ServiceProcess "tunnel" "powershell.exe" @(
      "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$tunnelScript`"",
      "-Hostname", $Hostname, "-CloudflaredPath", "`"$cloudflared`"", "-FrontendPort", "$FrontendPort"
    ) $repoRoot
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
    Wait-Http "https://$Hostname/api/v1/health" "Cloudflare public API" 15
  }
}
Write-Host "Backend health: $backendHealth" -ForegroundColor DarkCyan
Write-Host "Services run in the background. Keep this computer running while using Astro Fi."
