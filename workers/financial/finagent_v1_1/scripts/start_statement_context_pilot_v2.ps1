param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$PilotRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$PilotGatePath = Join-Path $PilotRoot 'runs\statement_context_20261103_b\operational_restart_002\gate_review.json'
if (-not (Test-Path -LiteralPath $PilotGatePath)) {
    throw 'Context pilot gate is not available. V10 was not changed and no credential was requested.'
}
$PilotGate = Get-Content -LiteralPath $PilotGatePath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($PilotGate.gate -ne 'PASS' -or $PilotGate.decision -ne 'ELIGIBLE_INTERNAL_REVIEWED_PILOT') {
    throw 'Context pilot gate has not passed. V10 was not changed and no credential was requested.'
}
$PilotArguments = @('-d', 'FinAgentFinalV1', '--exec', '/usr/bin/env',
    'PYTHONDONTWRITEBYTECODE=1', 'HF_HUB_OFFLINE=1', 'TRANSFORMERS_OFFLINE=1',
    'HF_HUB_DISABLE_TELEMETRY=1', 'TOKENIZERS_PARALLELISM=false',
    'SENTENCE_TRANSFORMERS_HOME=/mnt/d/experiments/finagent_final/.runtime_cache/sentence_transformers',
    'TIKTOKEN_CACHE_DIR=/mnt/d/experiments/finagent_final/.runtime_cache/tiktoken',
    'PYTHONPATH=/mnt/d/experiments/finagent_v1_1/src:/mnt/d/experiments/finagent_v1_1/scripts:/mnt/d/experiments/finagent_final/.venv/lib/python3.11/site-packages',
    '/mnt/d/experiments/finagent_v1_1/.venv/bin/python', '-B',
    '/mnt/d/experiments/finagent_v1_1/scripts/serve_statement_context_pilot_v2.py')
if ($CheckOnly) { $PilotArguments += '--check-only' }
# Python checks the gate, lock and frozen pins again before checking the port
# or asking for the provider key. It detaches its worker internally; this does
# not create a visible helper window or put a key on the command line.
& wsl.exe @PilotArguments
exit $LASTEXITCODE
