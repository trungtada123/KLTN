$ErrorActionPreference = 'Stop'
$Root = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$Run = Join-Path $Root 'runs\statement_integrated_20261103_a'
if (Test-Path -LiteralPath (Join-Path $Run 'live_attempt_001')) { throw 'Integrated evaluation already started; inspect it instead of restarting.' }
$Reg = Get-Content -LiteralPath (Join-Path $Run 'preregistration.json') -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($Pin in $Reg.implementation_pins.PSObject.Properties) {
    if ((Get-FileHash -LiteralPath (Join-Path $Root $Pin.Name)).Hash.ToLowerInvariant() -ne $Pin.Value) { throw ('Frozen integration drift: ' + $Pin.Name) }
}
$Private = Get-Content -LiteralPath (Join-Path $Root '.runtime_cache\pilot_a_v1\demo_access.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$Status = Invoke-RestMethod -Uri 'http://127.0.0.1:8788/v1/query/status' -TimeoutSec 5
$Runtime = Invoke-RestMethod -Uri 'http://127.0.0.1:8788/v1/runtime/status' -Headers @{Authorization=('Bearer ' + $Private.api_key)} -TimeoutSec 5
if ($Status.version -ne 'pilot-a-v10-dialogue' -or $Runtime.model_state -ne 'READY' -or $Runtime.generation_busy) { throw 'Expected idle, ready V10 before borrowing its GPU.' }
$Python = '/mnt/d/experiments/finagent_v1_1/.venv/bin/python'
& wsl.exe -d FinAgentFinalV1 --exec $Python -B '/mnt/d/experiments/finagent_v1_1/scripts/stop_candidate_a_dialogue_pilot_v1.py' --stop --wait-seconds 30
if ($LASTEXITCODE -ne 0) { throw 'V10 did not stop safely; no second model will be loaded.' }
$TrialExit = 1
try {
    & wsl.exe -d FinAgentFinalV1 --exec /usr/bin/env `
        'PYTHONDONTWRITEBYTECODE=1' 'HF_HUB_OFFLINE=1' 'TRANSFORMERS_OFFLINE=1' 'HF_HUB_DISABLE_TELEMETRY=1' 'TOKENIZERS_PARALLELISM=false' `
        'SENTENCE_TRANSFORMERS_HOME=/mnt/d/experiments/finagent_final/.runtime_cache/sentence_transformers' `
        'TIKTOKEN_CACHE_DIR=/mnt/d/experiments/finagent_final/.runtime_cache/tiktoken' `
        'PYTHONPATH=/mnt/d/experiments/finagent_v1_1/src:/mnt/d/experiments/finagent_v1_1/scripts:/mnt/d/experiments/finagent_final/.venv/lib/python3.11/site-packages' `
        $Python -B '/mnt/d/experiments/finagent_v1_1/scripts/run_statement_integrated_authorized_v1.py'
    $TrialExit = $LASTEXITCODE
} finally {
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'start_candidate_a_dialogue_pilot.ps1')
    if ($LASTEXITCODE -ne 0) { throw 'V10 restoration launcher failed.' }
}
exit $TrialExit
