[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$scriptPath = Join-Path $PSScriptRoot 'continue_live_r5_resume_20261021.ps1'
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($scriptPath, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count -ne 0) { throw ('Coordinator syntax errors: ' + ($parseErrors.Message -join '; ')) }

# Gia tri fixture co dinh chi de kiem plan; khong chap nhan actual source lam expected.
$runnerFixture = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
$verifierFixture = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
$planText = & $scriptPath -PlanOnly -ResumeRunnerSha256 $runnerFixture -CheckpointVerifierSha256 $verifierFixture
$plan = ($planText -join [Environment]::NewLine) | ConvertFrom-Json
$checks = 0
function Assert-Check([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
    $script:checks += 1
}

$expectedOrder = @('resume_baseline', 'verify_resumed_baseline_lock', 'behavior_audit', 'evaluate_baseline',
    'r5_preflight', 'r5_predict', 'evaluate_r5', 'pytest_v11')
Assert-Check (($plan.stages.name -join ',') -ceq ($expectedOrder -join ',')) 'Fixed stage order changed.'
Assert-Check ($plan.classification -ceq 'PLAN_ONLY_NO_INFERENCE_NETWORK_OR_GOLD') 'Plan-only classification changed.'
Assert-Check ($plan.processes_started -eq 0 -and $plan.waits_for_dead_pid -eq $false) 'Plan must start zero children and never wait for old PID.'
Assert-Check ($plan.baseline_classification -ceq 'RESUMED_SAME_FRESH_TASK_CHECKPOINT_NOT_NEW_EMBEDDINGS') 'Resumption classification changed.'
Assert-Check ($plan.original_fresh_attempt -ceq 'live_baseline_r5_20261020_b' -and
    $plan.embeddings_executed_in_resume_process -eq $false -and $plan.new_generation_for_all_100_required -eq $true) 'Original embedding origin/new generation scope changed.'
Assert-Check ($plan.original_audit_gaps_must_be_explicit -eq $true -and $plan.score_based_branching -eq $false -and
    $plan.max_concurrent_children -eq 1) 'Audit-gap, score, or concurrency contract changed.'
Assert-Check ($plan.source_attempt -ceq 'D:\experiments\finagent_v1_1\runs\live_baseline_r5_20261020_b' -and
    $plan.baseline_run -ceq 'D:\experiments\finagent_v1_1\runs\live_baseline_r5_resume_20261021_a' -and
    $plan.operational_directory -ceq 'D:\experiments\finagent_v1_1\runs\continuation_r5_resume_20261021_a') 'Append-only run boundaries changed.'
Assert-Check ($plan.source_pins.Count -eq 7) 'Source pin matrix changed.'
Assert-Check ($plan.source_pins[0].expected -ceq $runnerFixture -and $plan.source_pins[1].expected -ceq $verifierFixture -and
    $plan.supplied_expected_hashes_are_not_discovered_from_actual -eq $true) 'Reviewed supplied hashes were replaced.'
Assert-Check ($plan.all_source_pins_match -eq $false -and $plan.plan_only_does_not_authorize_execution -eq $true) 'Fixture hashes must not imply execution approval.'
$literalPins = @{
    'run_capability_r5.py' = '562e189cafc70ef4196d83d3fec50e5e97acc7d46609146c82f57611b283699b'
    'evaluate_capability_r5.py' = '336a9aee2a6120b80996cfbf73b2bb38c4cbd9b6714507bdd8c448fe3176e55f'
    'capability_r5.json' = '09adace313c7b08159ec915a6d4dc127c2ca2c11e86320ed84523f5745b0afcb'
    'audit_live_baseline_behavior_r5.py' = '13cb6012d0ce1d4bb528b8c2b465c984b94ccc1a9a6ec0fd73288b7b767e3483'
    'evaluate_live_baseline_r5.py' = '12d7dee494e69ce6359a0323e883d909d876fa5db10eb231904dcf0033178e79'
}
foreach ($name in $literalPins.Keys) {
    $pin = @($plan.source_pins | Where-Object { (Split-Path -Leaf $_.path) -ceq $name })
    Assert-Check ($pin.Count -eq 1 -and $pin[0].expected -ceq $literalPins[$name] -and $pin[0].passed -eq $true) ('Immutable source pin failed: ' + $name)
}
Assert-Check (-not (($planText -join '') -match 'qa_gold|questions_inference|GEMINI_API_KEY|LANDINGAI_API_KEY|\.env')) 'Plan exposed forbidden content or secret paths.'

$linuxOwn = '/mnt/d/experiments/finagent_v1_1'
$linuxBaseline = "$linuxOwn/runs/live_baseline_r5_resume_20261021_a"
foreach ($stage in $plan.stages) {
    if ($stage.name -eq 'verify_resumed_baseline_lock') {
        Assert-Check ($null -eq $stage.executable -and @($stage.arguments).Count -eq 0) 'Metadata stage must not launch a child.'
        continue
    }
    Assert-Check ($stage.executable -ceq 'wsl.exe' -and $stage.arguments[0] -ceq '-d' -and
        $stage.arguments[1] -ceq 'FinAgentFinalV1' -and $stage.arguments[2] -ceq '--exec' -and
        $stage.arguments[3] -ceq '/usr/bin/env' -and $stage.arguments[4] -ceq "PYTHONPATH=$linuxOwn/src" -and
        $stage.arguments[6] -ceq '-u' -and $stage.arguments[7] -ceq '-B') 'WSL exec/runtime boundary changed.'
    Assert-Check ($stage.arguments -notcontains '-c' -and $stage.arguments -notcontains '--require-escalated') 'Unexpected command shell or escalation flag.'
    $expectedPython = if ($stage.name -eq 'pytest_v11') { "$linuxOwn/.venv/bin/python" } else { '/mnt/d/experiments/finagent_final/.venv/bin/python' }
    Assert-Check ($stage.arguments[5] -ceq $expectedPython) 'Pinned heavy/light Python boundary changed.'
}
$resume = ($plan.stages | Where-Object { $_.name -ceq 'resume_baseline' }).arguments
Assert-Check (($resume[8..12] -join '|') -ceq ("$linuxOwn/scripts/resume_live_baseline_r5.py|--source-attempt|$linuxOwn/runs/live_baseline_r5_20261020_b|--output|$linuxBaseline")) 'Resume CLI argv changed.'
$behavior = ($plan.stages | Where-Object { $_.name -ceq 'behavior_audit' }).arguments
Assert-Check ($behavior -contains '--baseline' -and $behavior -contains $linuxBaseline -and
    $behavior -contains "$linuxOwn/runs/live_baseline_r5_behavior_audit_20261021_a") 'Behavior audit target changed.'
foreach ($name in @('r5_preflight', 'r5_predict')) {
    $arguments = ($plan.stages | Where-Object { $_.name -ceq $name }).arguments
    Assert-Check ($arguments -contains '--baseline' -and $arguments -contains $linuxBaseline) 'R5 must reference the resumed jointly locked baseline.'
}
$testArguments = ($plan.stages | Where-Object { $_.name -ceq 'pytest_v11' }).arguments
Assert-Check ($testArguments -contains 'pytest' -and $testArguments -contains "$linuxOwn/tests" -and
    $testArguments -contains "--junitxml=$linuxOwn/runs/tests_live_r5_resume_continuation_20261021_a.xml") 'Full-suite/new XML argv changed.'

$parameterNames = @($ast.ParamBlock.Parameters.Name.VariablePath.UserPath)
Assert-Check ($parameterNames -contains 'ResumeRunnerSha256' -and $parameterNames -contains 'CheckpointVerifierSha256') 'Required reviewed-hash parameters missing.'
foreach ($parameterName in @('ResumeRunnerSha256', 'CheckpointVerifierSha256')) {
    $parameter = $ast.ParamBlock.Parameters | Where-Object { $_.Name.VariablePath.UserPath -ceq $parameterName }
    Assert-Check ($parameter.Extent.Text -match 'Mandatory\s*=\s*\$true' -and
        $parameter.Extent.Text -match 'ValidatePattern') 'Reviewed hashes must be mandatory and SHA256 validated.'
}
$commands = @($ast.FindAll({ param($node) $node -is [System.Management.Automation.Language.CommandAst] }, $true))
Assert-Check (@($commands | Where-Object { $_.GetCommandName() -in @('Get-Process', 'Start-Sleep') }).Count -eq 0) 'Coordinator still waits for a dead process.'
$startProcess = @($commands | Where-Object { $_.GetCommandName() -ceq 'Start-Process' })
Assert-Check ($startProcess.Count -eq 1 -and $startProcess[0].Extent.Text -match '-WindowStyle Hidden') 'Child launch must stay hidden and sequential.'

# Chi nap cac ham gate tu AST; khong chay phan launch/coordinator.
foreach ($functionName in @('Assert-Boolean', 'Assert-ResumptionMetadata', 'Assert-CheckpointReceipt')) {
    $definition = $ast.Find({ param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -ceq $functionName
    }, $true)
    . ([scriptblock]::Create($definition.Extent.Text))
}
$resumeClassification = 'RESUMED_SAME_FRESH_TASK_CHECKPOINT_NOT_NEW_EMBEDDINGS'
$provenanceBasis = 'ORIGINAL_PREREGISTERED_CODE_AND_PERSISTED_RUNTIME_DECLARATIONS_NOT_RECOVERED_EVENTS'
$originalIsolationBasis = 'PINNED_PREREGISTERED_GUARD_CONTROL_FLOW_AND_PERSISTED_DECLARATIONS_NOT_RECOVERED_RUNTIME_EVENTS'
$linuxSourceAttempt = "$linuxOwn/runs/live_baseline_r5_20261020_b"
$contextFixture = [pscustomobject]@{
    classification = $resumeClassification; original_fresh_attempt = 'live_baseline_r5_20261020_b';
    origin_date = '2026-10-20'; resume_date = '2026-10-21'; provenance_basis = $provenanceBasis;
    original_attempt_zero_gold_read_evidence = $originalIsolationBasis; gold_content_reads_observed_in_resume_process = 0;
    resumed_from_same_fresh_attempt = $true; embeddings_executed_in_resume_process = $false;
    new_generation_executed_in_resume_process = $true; cached_historical_final_predictions_used = $false;
    audit_gaps = [pscustomobject]@{ original_runtime_event_log_missing = $true; original_checkpoint_hashes_at_write_missing = $true }
}
Assert-ResumptionMetadata $contextFixture 'synthetic_context'
Assert-Check $true 'Valid synthetic resumption context should pass.'
foreach ($field in @('embeddings_executed_in_resume_process', 'new_generation_executed_in_resume_process', 'cached_historical_final_predictions_used')) {
    $invalid = $contextFixture | ConvertTo-Json -Depth 8 | ConvertFrom-Json
    $invalid.$field = -not $invalid.$field
    $rejected = $false
    try { Assert-ResumptionMetadata $invalid 'synthetic_invalid_context' } catch { $rejected = $true }
    Assert-Check $rejected ('Context gate accepted an invalid flag: ' + $field)
}
$invalid = $contextFixture | ConvertTo-Json -Depth 8 | ConvertFrom-Json
$invalid.audit_gaps.original_runtime_event_log_missing = $false
$rejected = $false
try { Assert-ResumptionMetadata $invalid 'synthetic_hidden_gap' } catch { $rejected = $true }
Assert-Check $rejected 'Context gate accepted a hidden original audit gap.'

$checkpointFiles = [ordered]@{}
$datasetProofs = [ordered]@{}
foreach ($dataset in @('sawaco_dev', 'acb_dev2')) {
    foreach ($index in 1..30) { $checkpointFiles["$dataset/synthetic_$index.json"] = @{ sha256 = $runnerFixture; size_bytes = 1 } }
    $datasetProofs[$dataset] = [ordered]@{
        qa_count = 50; qa_ids = @(1..50 | ForEach-Object { 'synthetic_' + $_ });
        c1_chunk_count = $(if ($dataset -ceq 'sawaco_dev') { 137 } else { 426 });
        upstream_exact = $true; atomic_candidates_exact = $true; bm25_top20_exact = $true;
        raw_rrf_exact_from_saved_dense = $true; s2_rrf_exact_from_saved_base_scores = $true;
        downstream_and_prompts_exact = $true; original_runtime_fresh_embedding_declaration = $true;
        fresh_embeddings_recomputed_by_verifier = $false
    }
}
$checkpointFixture = [ordered]@{
    status = 'CHECKPOINT_VALIDATED_FOR_RESUMPTION'; schema_version = 'checkpoint_resumption_verification_r5_v2';
    source_attempt = $linuxSourceAttempt; original_implementation_pin_count = 35; original_dependency_pin_count = 1;
    audit_scope = 'THIS_OFFLINE_VERIFIER_ONLY_NOT_RECOVERED_PRECRASH_EVENTS';
    original_runtime_isolation_evidence = 'PINNED_ORIGINAL_GUARD_CALLGRAPH_AND_PERSISTED_DECLARATIONS_ONLY';
    gold_content_reads_in_verifier = 0; fpt_content_reads_in_verifier = 0; external_network_calls_in_verifier = 0;
    socket_audit_events_in_verifier = 0;
    runtime_bootstrap = @{
        scope = 'TIKTOKEN_IMPORT_ONLY'; probe_policy = 'EXACT_URLLIB3_HAS_IPV6_AF_INET6_STREAM_LOOPBACK_EPHEMERAL_ONLY';
        events = @(); socket_allocation_audit_events = 0; loopback_bind_audit_events = 0;
        external_connect_dns_send_audit_events = 0; denied_events = @()
    };
    checkpoint_files = $checkpointFiles; datasets = $datasetProofs;
    original_implementation_pins_verified = $true; original_dependency_pins_verified = $true;
    checkpoint_hashes_are_seal_now_only = $true; checkpoint_hashes_sealed_before_interruption = $false;
    original_runtime_eventlog_available = $false; original_fresh_runtime_recertified = $false;
    fresh_embeddings_executed_in_verifier = $false; accuracy_evaluated = $false;
    partial_generation_outputs_consumed = $false; historical_prediction_content_consumed = $false
} | ConvertTo-Json -Depth 12 | ConvertFrom-Json
Assert-CheckpointReceipt $checkpointFixture
Assert-Check $true 'Valid synthetic checkpoint receipt should pass.'
foreach ($field in @('original_implementation_pins_verified', 'checkpoint_hashes_sealed_before_interruption', 'historical_prediction_content_consumed')) {
    $invalid = $checkpointFixture | ConvertTo-Json -Depth 12 | ConvertFrom-Json
    $invalid.$field = -not $invalid.$field
    $rejected = $false
    try { Assert-CheckpointReceipt $invalid } catch { $rejected = $true }
    Assert-Check $rejected ('Checkpoint gate accepted an invalid flag: ' + $field)
}
$invalid = $checkpointFixture | ConvertTo-Json -Depth 12 | ConvertFrom-Json
$invalid.datasets.acb_dev2.downstream_and_prompts_exact = $false
$rejected = $false
try { Assert-CheckpointReceipt $invalid } catch { $rejected = $true }
Assert-Check $rejected 'Checkpoint gate accepted a failed downstream replay.'

$runtimeFixture = $checkpointFixture | ConvertTo-Json -Depth 12 | ConvertFrom-Json
$runtimeFixture.runtime_bootstrap.socket_allocation_audit_events = 1
$runtimeFixture.runtime_bootstrap.loopback_bind_audit_events = 1
$runtimeFixture.runtime_bootstrap.events = @(@{ event = 'socket.__new__' }, @{ event = 'socket.bind' })
$runtimeFixture.socket_audit_events_in_verifier = 2
Assert-CheckpointReceipt $runtimeFixture
Assert-Check $true 'Recorded narrow runtime allocation/bind events should pass without success claims.'
foreach ($failure in @('scope', 'probe_policy', 'too_many_allocations', 'bind_without_allocation',
        'external_io', 'denied', 'event_count', 'string_counter')) {
    $invalid = $runtimeFixture | ConvertTo-Json -Depth 12 | ConvertFrom-Json
    switch ($failure) {
        'scope' { $invalid.runtime_bootstrap.scope = 'UNRESTRICTED_IMPORT' }
        'probe_policy' { $invalid.runtime_bootstrap.probe_policy = 'ANY_SOCKET' }
        'too_many_allocations' { $invalid.runtime_bootstrap.socket_allocation_audit_events = 2 }
        'bind_without_allocation' { $invalid.runtime_bootstrap.socket_allocation_audit_events = 0 }
        'external_io' { $invalid.runtime_bootstrap.external_connect_dns_send_audit_events = 1 }
        'denied' { $invalid.runtime_bootstrap.denied_events = @(@{ event = 'socket.connect' }) }
        'event_count' { $invalid.socket_audit_events_in_verifier = 0 }
        'string_counter' { $invalid.runtime_bootstrap.socket_allocation_audit_events = '1' }
    }
    $rejected = $false
    try { Assert-CheckpointReceipt $invalid } catch { $rejected = $true }
    Assert-Check $rejected ('Checkpoint gate accepted invalid bootstrap metadata: ' + $failure)
}

[pscustomobject]@{
    status = 'PASS_RESUME_COORDINATOR_SYNTAX_AND_PLAN_ONLY'
    checks = $checks
    processes_started = 0
    inference_executed = $false
    network_calls = 0
    gold_content_reads = 0
    fixture_expected_hashes_used_only_for_plan = $true
    stage_order = $expectedOrder
} | ConvertTo-Json -Depth 8
