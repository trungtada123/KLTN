$ErrorActionPreference = 'Stop'
$PilotRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$PilotGatePath = Join-Path $PilotRoot 'runs\query_confirm_fixed_pilot_20261102_a\gate_review.json'
if (-not (Test-Path -LiteralPath $PilotGatePath)) {
    throw 'AI confirmation pilot gate has not been reviewed. Current pilot was not changed.'
}
$PilotGate = Get-Content -LiteralPath $PilotGatePath -Encoding UTF8 -Raw | ConvertFrom-Json
if ($PilotGate.gate -ne 'PASS') {
    throw 'AI confirmation gate is FAIL; this candidate is staged only. Current pilot was not changed.'
}
$PilotPort = 8788
$PilotListeners = @(Get-NetTCPConnection -LocalPort $PilotPort -State Listen -ErrorAction SilentlyContinue)
if ($PilotListeners.Count -gt 0) {
    try {
        $PilotHealth = Invoke-RestMethod -Uri "http://127.0.0.1:$PilotPort/health" -TimeoutSec 3
        if ($PilotHealth.mode -eq 'INTERNAL_PILOT_A' -and -not $PilotHealth.production_verified -and (Invoke-RestMethod -Uri 'http://127.0.0.1:8788/v1/ai-interpretation/status' -TimeoutSec 3).version -eq 'pilot-a-v8-confirm-fixed') {
            Write-Output "Candidate A pilot is already running: http://127.0.0.1:$PilotPort/"
            exit 0
        }
    } catch {}
    throw 'Port 8788 belongs to another process; no process was stopped.'
}
$PilotCache = Join-Path $PilotRoot '.runtime_cache\pilot_a_v1'
[IO.Directory]::CreateDirectory($PilotCache) | Out-Null
$PilotIdentity = [Security.Principal.WindowsIdentity]::GetCurrent().User
$PilotAllowedSids = @($PilotIdentity.Value, 'S-1-5-18')
$PilotAcl = Get-Acl -LiteralPath $PilotCache
if (-not $PilotAcl.AreAccessRulesProtected) {
    & icacls.exe $PilotCache '/grant:r' ('*' + $PilotIdentity.Value + ':(OI)(CI)F') '*S-1-5-18:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not protect private pilot credential directory.' }
    & icacls.exe $PilotCache '/inheritance:r' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not remove inherited permissions from private pilot directory.' }
    $PilotAcl = Get-Acl -LiteralPath $PilotCache
}
foreach ($PilotRule in $PilotAcl.Access) {
    $PilotRuleSid = $PilotRule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
    if ($PilotRule.AccessControlType -eq 'Allow' -and $PilotRuleSid -notin $PilotAllowedSids) {
        throw 'Private pilot directory grants another identity access; credentials were not created.'
    }
}
$PilotStamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ')
$PilotStdout = Join-Path $PilotCache ("stdout_" + $PilotStamp + '.log')
$PilotStderr = Join-Path $PilotCache ("stderr_" + $PilotStamp + '.log')
$PilotArguments = @('-d', 'FinAgentFinalV1', '--exec', '/usr/bin/env',
    'PYTHONDONTWRITEBYTECODE=1',
    'SENTENCE_TRANSFORMERS_HOME=/mnt/d/experiments/finagent_final/.runtime_cache/sentence_transformers',
    'TIKTOKEN_CACHE_DIR=/mnt/d/experiments/finagent_final/.runtime_cache/tiktoken',
    'HF_HUB_OFFLINE=1', 'TRANSFORMERS_OFFLINE=1', 'HF_HUB_DISABLE_TELEMETRY=1', 'TOKENIZERS_PARALLELISM=false',
    'PYTHONPATH=/mnt/d/experiments/finagent_v1_1/src:/mnt/d/experiments/finagent_v1_1/scripts:/mnt/d/experiments/finagent_final/.venv/lib/python3.11/site-packages',
    '/mnt/d/experiments/finagent_v1_1/.venv/bin/python', '-B', '-m', 'finagent_pilot_confirm_fixed',
    '--config', '/mnt/d/experiments/finagent_v1_1/configs/pilot_a_confirm_fixed.local.json', '--local-demo')
$PilotProcess = Start-Process -FilePath 'wsl.exe' -ArgumentList $PilotArguments -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $PilotStdout -RedirectStandardError $PilotStderr
$PilotReceipt = @{ windows_launcher_pid = $PilotProcess.Id; mode = 'CANDIDATE_A_LOCAL_PILOT_DRAFT';
    url = "http://127.0.0.1:$PilotPort/"; timestamp = $PilotStamp; stdout = $PilotStdout; stderr = $PilotStderr;
    source_manifest = 'configs/pilot_source_manifest.json'; candidate = 'A';
    production_approved = $false; public_network_exposed = $false }
[IO.File]::WriteAllText((Join-Path $PilotCache ('confirm_fixed_process_' + $PilotStamp + '.json')),
    ($PilotReceipt | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
for ($PilotAttempt = 0; $PilotAttempt -lt 150; $PilotAttempt++) {
    if ($PilotProcess.HasExited) {
        throw ('Candidate A service failed; inspect ' + $PilotStderr)
    }
    try {
        $PilotHealth = Invoke-RestMethod -Uri "http://127.0.0.1:$PilotPort/health" -TimeoutSec 2
        if ($PilotHealth.mode -eq 'INTERNAL_PILOT_A' -and -not $PilotHealth.production_verified -and (Invoke-RestMethod -Uri 'http://127.0.0.1:8788/v1/ai-interpretation/status' -TimeoutSec 3).version -eq 'pilot-a-v8-confirm-fixed') {
            Write-Output "CANDIDATE_A_PILOT_DRAFT http://127.0.0.1:$PilotPort/"
            Write-Output ('Private credential file: ' + (Join-Path $PilotCache 'demo_access.json'))
            exit 0
        }
    } catch {}
    Start-Sleep -Milliseconds 1000
}
throw ('Candidate A service did not become healthy; inspect ' + $PilotStderr)
