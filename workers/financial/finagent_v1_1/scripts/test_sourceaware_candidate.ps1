$ErrorActionPreference = 'Stop'
$Root = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$Run = Join-Path $Root 'runs\v10_quality_revision_20261103_a'
$Prereg = Get-Content -LiteralPath (Join-Path $Run 'preregistration.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($Prereg.status -ne 'FROZEN_SOURCEAWARE_SINGLE_CANDIDATE') { throw 'Candidate has not been frozen.' }
foreach ($Pin in $Prereg.implementation_pins.PSObject.Properties) {
    if ((Get-FileHash -LiteralPath (Join-Path $Root $Pin.Name) -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Pin.Value) { throw ('Frozen candidate drift: ' + $Pin.Name) }
}
foreach ($Name in @('manual_http_trace.jsonl','manual_outcomes.jsonl','manual_predictions_lock.json')) {
    if (Test-Path -LiteralPath (Join-Path $Run $Name)) { throw 'Evaluation already started. Inspect its authoritative process/receipts.' }
}
$Access = Get-Content -LiteralPath (Join-Path $Root '.runtime_cache\pilot_a_v1\demo_access.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$Runtime = Invoke-RestMethod -Uri 'http://127.0.0.1:8788/v1/runtime/status' -Headers @{Authorization=('Bearer ' + $Access.api_key)} -TimeoutSec 10
$Status = Invoke-RestMethod -Uri 'http://127.0.0.1:8788/v1/query/status' -TimeoutSec 10
if ($Status.version -ne 'pilot-a-v10-dialogue' -or $Runtime.generation_busy -or $Runtime.model_state -ne 'READY') { throw 'Expected idle, ready V10 before borrowing its GPU.' }
$Python = '/mnt/d/experiments/finagent_v1_1/.venv/bin/python'
$Stop = '/mnt/d/experiments/finagent_v1_1/scripts/stop_candidate_a_dialogue_pilot_v1.py'
& wsl.exe -d FinAgentFinalV1 --exec $Python -B $Stop --stop --wait-seconds 30
if ($LASTEXITCODE -ne 0) { throw 'Exact V10 did not stop cleanly; do not load a second GPU model.' }
$EvalExit = 1
try {
    & wsl.exe -d FinAgentFinalV1 --exec /usr/bin/env `
       'PYTHONDONTWRITEBYTECODE=1' 'HF_HUB_OFFLINE=1' 'TRANSFORMERS_OFFLINE=1' 'HF_HUB_DISABLE_TELEMETRY=1' 'TOKENIZERS_PARALLELISM=false' `
       'SENTENCE_TRANSFORMERS_HOME=/mnt/d/experiments/finagent_final/.runtime_cache/sentence_transformers' `
       'TIKTOKEN_CACHE_DIR=/mnt/d/experiments/finagent_final/.runtime_cache/tiktoken' `
       'PYTHONPATH=/mnt/d/experiments/finagent_v1_1/src:/mnt/d/experiments/finagent_v1_1/scripts:/mnt/d/experiments/finagent_final/.venv/lib/python3.11/site-packages' `
       $Python -B '/mnt/d/experiments/finagent_v1_1/scripts/run_sourceaware_eval_v1.py'
    $EvalExit = $LASTEXITCODE
} finally {
    # The evaluation candidate never binds a user-facing listener. Restore V10
    # before content review, even if the evaluation process failed.
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'start_candidate_a_dialogue_pilot.ps1')
    if ($LASTEXITCODE -ne 0) { throw 'V10 restoration launcher failed.' }
}
exit $EvalExit
