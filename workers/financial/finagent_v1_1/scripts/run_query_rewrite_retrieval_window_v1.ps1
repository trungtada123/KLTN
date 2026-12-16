$ErrorActionPreference = 'Stop'
$RewriteRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$RewriteExecution = Join-Path $RewriteRoot 'runs\query_rewrite_experiment_20261102_a\execution'
if (-not (Test-Path -LiteralPath (Join-Path $RewriteExecution 'generation_lock.json'))) {
    throw 'All 150 rewrite outcomes must be locked before the retrieval window.'
}
$RewriteWindow = Join-Path $RewriteRoot ('runs\query_rewrite_experiment_20261102_a\service_window_' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ'))
[IO.Directory]::CreateDirectory($RewriteWindow) | Out-Null
function Write-RewriteReceipt($Name, $Value) {
    $RewriteTarget = Join-Path $RewriteWindow $Name
    $RewriteBytes = [Text.UTF8Encoding]::new($false).GetBytes(($Value | ConvertTo-Json -Depth 10) + "`n")
    $RewriteStream = [IO.File]::Open($RewriteTarget, [IO.FileMode]::CreateNew)
    try { $RewriteStream.Write($RewriteBytes, 0, $RewriteBytes.Length) } finally { $RewriteStream.Dispose() }
}
$RewriteConfig = Join-Path $RewriteRoot 'configs\pilot_a_layered.local.json'
$RewriteOriginalConfigSha = (Get-FileHash -LiteralPath $RewriteConfig -Algorithm SHA256).Hash.ToLowerInvariant()
$RewriteCredentials = Get-Content -LiteralPath (Join-Path $RewriteRoot '.runtime_cache\pilot_a_v1\demo_access.json') -Encoding UTF8 -Raw | ConvertFrom-Json
$RewriteHeaders = @{ Authorization = 'Bearer ' + $RewriteCredentials.api_key }
$RewriteStopped = $false
$RewritePredictCode = $null
try {
    $RewriteListeners = @(Get-NetTCPConnection -LocalPort 8788 -State Listen -ErrorAction SilentlyContinue)
    if ($RewriteListeners.Count -gt 0) {
    $RewriteRuntime = Invoke-RestMethod -Uri 'http://127.0.0.1:8788/v1/runtime/status' -Headers $RewriteHeaders -TimeoutSec 10
    if ($RewriteRuntime.model_state -ne 'READY' -or $RewriteRuntime.generation_busy -or $RewriteRuntime.active_count -ne 0) {
        throw 'Pilot has active work or is not READY; no process stopped. Retry this resource window after it is idle.'
    }
    $RewriteProcesses = & wsl.exe -d FinAgentFinalV1 --exec /bin/ps -eo pid,args
    $RewriteMatches = @($RewriteProcesses | Where-Object { $_ -match '^\s*(\d+)\s+/mnt/d/experiments/finagent_v1_1/\.venv/bin/python -B -m finagent_pilot_layered --config /mnt/d/experiments/finagent_v1_1/configs/pilot_a_layered\.local\.json --local-demo\s*$' })
    if ($RewriteMatches.Count -ne 1 -or $RewriteMatches[0] -notmatch '^\s*(\d+)\s+') {
        throw 'Cannot verify the exact own pilot process; no process stopped.'
    }
    $RewritePilotPid = [int]$Matches[1]
    Write-RewriteReceipt 'start.json' @{ created_at = [DateTime]::UtcNow.ToString('o');
        reason = 'One shared 4GB GPU: graceful resource handoff for preregistered retrieval';
        verified_own_service_pid = $RewritePilotPid; original_runtime = $RewriteRuntime;
        original_config_sha256 = $RewriteOriginalConfigSha; service_configuration_modified = $false;
        other_apps_stopped = $false; active_generation_observed = $false }
    & wsl.exe -d FinAgentFinalV1 --exec /bin/kill -TERM $RewritePilotPid
    if ($LASTEXITCODE -ne 0) { throw 'Graceful stop request failed.' }
    $RewriteStopped = $true
    $RewriteGone = $false
    for ($RewriteCheck = 0; $RewriteCheck -lt 30; $RewriteCheck++) {
        Start-Sleep -Seconds 2
        $RewriteListener = @(Get-NetTCPConnection -LocalPort 8788 -State Listen -ErrorAction SilentlyContinue)
        if ($RewriteListener.Count -eq 0) { $RewriteGone = $true; break }
    }
    if (-not $RewriteGone) { throw 'Pilot did not finish its graceful shutdown; no force-kill used.' }
    } else {
        # A terminated WSL session can leave the already-authorized pilot
        # absent. Do not start a second encoder merely to stop it again.
        Write-RewriteReceipt 'start.json' @{ created_at = [DateTime]::UtcNow.ToString('o');
            reason = 'Pilot listener absent after interrupted WSL session; run retrieval, then restore unchanged service';
            verified_own_service_pid = $null; no_listener_observed = $true;
            original_config_sha256 = $RewriteOriginalConfigSha; service_configuration_modified = $false;
            other_apps_stopped = $false; active_generation_observed = $false }
        $RewriteStopped = $true
    }
    Write-Output 'RETRIEVAL_RESOURCE_WINDOW_STARTED: identical pilot config will be restored in finally.'
    [IO.Directory]::CreateDirectory((Join-Path $RewriteRoot '.runtime_cache\query_rewrite_tmp')) | Out-Null
    $RewriteArguments = @('-d', 'FinAgentFinalV1', '--exec', '/usr/bin/env',
        'PYTHONDONTWRITEBYTECODE=1', 'HF_HUB_OFFLINE=1', 'TRANSFORMERS_OFFLINE=1',
        'TMPDIR=/mnt/d/experiments/finagent_v1_1/.runtime_cache/query_rewrite_tmp',
        'PYTHONPYCACHEPREFIX=/mnt/d/experiments/finagent_v1_1/.runtime_cache/query_rewrite_pycache',
        'HF_HUB_DISABLE_TELEMETRY=1', 'TOKENIZERS_PARALLELISM=false',
        'SENTENCE_TRANSFORMERS_HOME=/mnt/d/experiments/finagent_final/.runtime_cache/sentence_transformers',
        'TIKTOKEN_CACHE_DIR=/mnt/d/experiments/finagent_final/.runtime_cache/tiktoken',
        'PYTHONPATH=/mnt/d/experiments/finagent_v1_1/src:/mnt/d/experiments/finagent_v1_1/scripts:/mnt/d/experiments/finagent_final/.venv/lib/python3.11/site-packages',
        '/mnt/d/experiments/finagent_v1_1/.venv/bin/python', '-B',
        '/mnt/d/experiments/finagent_v1_1/scripts/run_query_rewrite_runtime_adapter_v1.py', '--predict')
    $RewriteProcess = Start-Process -FilePath 'wsl.exe' -ArgumentList $RewriteArguments -WindowStyle Hidden -PassThru -Wait `
        -RedirectStandardOutput (Join-Path $RewriteWindow 'predict.stdout.log') `
        -RedirectStandardError (Join-Path $RewriteWindow 'predict.stderr.log')
    $RewritePredictCode = $RewriteProcess.ExitCode
    Write-RewriteReceipt 'retrieval_process.json' @{ completed_at = [DateTime]::UtcNow.ToString('o'); exit_code = $RewritePredictCode;
        prediction_lock_present = (Test-Path -LiteralPath (Join-Path $RewriteExecution 'prediction_lock.json')) }
} finally {
    if ($RewriteStopped) {
        if ((Get-FileHash -LiteralPath $RewriteConfig -Algorithm SHA256).Hash.ToLowerInvariant() -ne $RewriteOriginalConfigSha) {
            throw 'Pilot config drifted: restore requires investigating the changed config.'
        }
        $RewriteRestart = Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $PSScriptRoot 'start_candidate_a_layered_pilot.ps1')) `
            -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $RewriteWindow 'restart.stdout.log') `
            -RedirectStandardError (Join-Path $RewriteWindow 'restart.stderr.log')
        # Wait only for the launcher. Start-Process -Wait waits descendants too,
        # which would keep this resource window open for the service lifetime.
        $RewriteRestart.WaitForExit()
        $RewriteHealth = $null
        try { $RewriteHealth = Invoke-RestMethod -Uri 'http://127.0.0.1:8788/health' -TimeoutSec 5 } catch {}
        Write-RewriteReceipt 'restore.json' @{ completed_at = [DateTime]::UtcNow.ToString('o');
            restart_exit_code = $RewriteRestart.ExitCode; health = $RewriteHealth;
            original_config_sha256 = $RewriteOriginalConfigSha; service_configuration_modified = $false }
        Write-Output ('PILOT_RESTARTED health=' + $RewriteHealth.status + '; receipts=' + $RewriteWindow)
    }
}
if ($RewritePredictCode -ne 0) { throw ('Retrieval stopped; preserve attempt and inspect logs in ' + $RewriteWindow) }
