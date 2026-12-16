[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{64}$')]
    [string]$ResumeRunnerSha256,
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{64}$')]
    [string]$CheckpointVerifierSha256,
    [switch]$PlanOnly
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$project = 'D:\experiments'
$own = Join-Path $project 'finagent_v1_1'
$sourceAttempt = Join-Path $own 'runs\live_baseline_r5_20261020_b'
$baseline = Join-Path $own 'runs\live_baseline_r5_resume_20261021_a'
$operational = Join-Path $own 'runs\continuation_r5_resume_20261021_a'
$behavior = Join-Path $own 'runs\live_baseline_r5_behavior_audit_20261021_a'
$upgrade = Join-Path $own 'runs\capability_r5_20261021_a'
$preflight = Join-Path $own 'runs\capability_r5_preflight_20261021_a'
$xmlWindows = Join-Path $own 'runs\tests_live_r5_resume_continuation_20261021_a.xml'
$linuxProject = '/mnt/d/experiments'
$linuxOwn = "$linuxProject/finagent_v1_1"
$linuxSourceAttempt = "$linuxOwn/runs/live_baseline_r5_20261020_b"
$linuxBaseline = "$linuxOwn/runs/live_baseline_r5_resume_20261021_a"
$linuxBehavior = "$linuxOwn/runs/live_baseline_r5_behavior_audit_20261021_a"
$linuxUpgrade = "$linuxOwn/runs/capability_r5_20261021_a"
$linuxPreflight = "$linuxOwn/runs/capability_r5_preflight_20261021_a"
$heavyPython = "$linuxProject/finagent_final/.venv/bin/python"
$lightPython = "$linuxOwn/.venv/bin/python"
$xml = "$linuxOwn/runs/tests_live_r5_resume_continuation_20261021_a.xml"
$resumeClassification = 'RESUMED_SAME_FRESH_TASK_CHECKPOINT_NOT_NEW_EMBEDDINGS'
$provenanceBasis = 'ORIGINAL_PREREGISTERED_CODE_AND_PERSISTED_RUNTIME_DECLARATIONS_NOT_RECOVERED_EVENTS'
$originalIsolationBasis = 'PINNED_PREREGISTERED_GUARD_CONTROL_FLOW_AND_PERSISTED_DECLARATIONS_NOT_RECOVERED_RUNTIME_EVENTS'
$activeChild = $null

# Hai hash moi phai do nguoi goi cung cap sau review; khong tu lay actual lam expected.
$sourcePins = @(
    @{ relative = 'scripts\resume_live_baseline_r5.py'; expected = $ResumeRunnerSha256 },
    @{ relative = 'scripts\verify_live_baseline_checkpoint_r5.py'; expected = $CheckpointVerifierSha256 },
    @{ relative = 'scripts\run_capability_r5.py'; expected = '562e189cafc70ef4196d83d3fec50e5e97acc7d46609146c82f57611b283699b' },
    @{ relative = 'scripts\evaluate_capability_r5.py'; expected = '336a9aee2a6120b80996cfbf73b2bb38c4cbd9b6714507bdd8c448fe3176e55f' },
    @{ relative = 'configs\capability_r5.json'; expected = '09adace313c7b08159ec915a6d4dc127c2ca2c11e86320ed84523f5745b0afcb' },
    @{ relative = 'scripts\audit_live_baseline_behavior_r5.py'; expected = '13cb6012d0ce1d4bb528b8c2b465c984b94ccc1a9a6ec0fd73288b7b767e3483' },
    @{ relative = 'scripts\evaluate_live_baseline_r5.py'; expected = '12d7dee494e69ce6359a0323e883d909d876fa5db10eb231904dcf0033178e79' }
)

function Get-PinChecks {
    return @(foreach ($pin in $sourcePins) {
        $path = Join-Path $own $pin.relative
        $actual = if (Test-Path -LiteralPath $path -PathType Leaf) {
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        } else { $null }
        [pscustomobject]@{ path = $path; expected = $pin.expected; actual = $actual; passed = ($actual -ceq $pin.expected) }
    })
}

function Assert-Pins {
    $checks = @(Get-PinChecks)
    if (@($checks | Where-Object { -not $_.passed }).Count -ne 0) {
        throw 'STOP_IMPLEMENTATION_HASH_DRIFT: reviewed expected hashes are immutable.'
    }
    return $checks
}

function Get-WslArguments([string]$Python, [string[]]$Tail) {
    return @('-d', 'FinAgentFinalV1', '--exec', '/usr/bin/env', "PYTHONPATH=$linuxOwn/src", $Python, '-u', '-B') + $Tail
}

$stages = @(
    [pscustomobject]@{ name = 'resume_baseline'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $heavyPython @(
        "$linuxOwn/scripts/resume_live_baseline_r5.py", '--source-attempt', $linuxSourceAttempt,
        '--output', $linuxBaseline)); mode = 'SAME_FRESH_CHECKPOINT_NEW_ALL_100_PRODUCTION_GENERATION_NO_GOLD' },
    [pscustomobject]@{ name = 'verify_resumed_baseline_lock'; executable = $null; arguments = @(); mode = 'LOCK_AND_RESUMPTION_METADATA_ONLY' },
    [pscustomobject]@{ name = 'behavior_audit'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $heavyPython @(
        "$linuxOwn/scripts/audit_live_baseline_behavior_r5.py", '--project-root', $linuxProject,
        '--baseline', $linuxBaseline, '--output', $linuxBehavior)); mode = 'POST_LOCK_AUDIT_NOT_ACCURACY_NO_GOLD' },
    [pscustomobject]@{ name = 'evaluate_baseline'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $heavyPython @(
        "$linuxOwn/scripts/evaluate_live_baseline_r5.py", '--project-root', $linuxProject,
        '--output', $linuxBaseline)); mode = 'UNCHANGED_POST_LOCK_EVALUATION' },
    [pscustomobject]@{ name = 'r5_preflight'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $heavyPython @(
        "$linuxOwn/scripts/run_capability_r5.py", '--project-root', $linuxProject, '--stage', 'preflight',
        '--baseline', $linuxBaseline, '--output', $linuxPreflight)); mode = 'NO_MODEL_CALLS' },
    [pscustomobject]@{ name = 'r5_predict'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $heavyPython @(
        "$linuxOwn/scripts/run_capability_r5.py", '--project-root', $linuxProject, '--stage', 'predict',
        '--baseline', $linuxBaseline, '--output', $linuxUpgrade)); mode = 'NEW_R5_EMBEDDINGS_AND_ARMS_NO_GOLD' },
    [pscustomobject]@{ name = 'evaluate_r5'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $heavyPython @(
        "$linuxOwn/scripts/evaluate_capability_r5.py", '--project-root', $linuxProject,
        '--output', $linuxUpgrade)); mode = 'UNCHANGED_POST_JOINT_LOCK_EVALUATION' },
    [pscustomobject]@{ name = 'pytest_v11'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $lightPython @(
        '-m', 'pytest', "$linuxOwn/tests", '-q', '--capture=sys',
        "--basetemp=$linuxOwn/.runtime_cache/pytest_live_r5_resume_continuation_20261021_a", "--junitxml=$xml")); mode = 'FULL_SUITE_AFTER_ALL_MODEL_WORKLOADS' }
)

if ($PlanOnly) {
    $planPinChecks = @(Get-PinChecks)
    [pscustomobject]@{
        classification = 'PLAN_ONLY_NO_INFERENCE_NETWORK_OR_GOLD'
        baseline_classification = $resumeClassification
        original_fresh_attempt = 'live_baseline_r5_20261020_b'
        source_attempt = $sourceAttempt
        baseline_run = $baseline
        operational_directory = $operational
        behavior_audit_directory = $behavior
        source_pins = $planPinChecks
        all_source_pins_match = (@($planPinChecks | Where-Object { -not $_.passed }).Count -eq 0)
        plan_only_does_not_authorize_execution = $true
        supplied_expected_hashes_are_not_discovered_from_actual = $true
        stages = $stages
        source_package_runtime_unchanged = $true
        embeddings_executed_in_resume_process = $false
        new_generation_for_all_100_required = $true
        original_audit_gaps_must_be_explicit = $true
        waits_for_dead_pid = $false
        score_based_branching = $false
        max_concurrent_children = 1
        processes_started = 0
    } | ConvertTo-Json -Depth 12
    return
}

function Write-NewJson([string]$Path, $Value) {
    $bytes = [System.Text.Encoding]::UTF8.GetBytes(($Value | ConvertTo-Json -Depth 30) + "`n")
    $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write)
    try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Dispose() }
}

function Write-Receipt([string]$Name, $Details) {
    Write-NewJson (Join-Path $operational ($Name + '.json')) ([ordered]@{
        timestamp_utc = [DateTime]::UtcNow.ToString('o')
        stage = $Name
        details = $Details
        baseline_classification = $resumeClassification
        original_fresh_attempt = 'live_baseline_r5_20261020_b'
        embeddings_executed_in_resume_process = $false
        source_package_runtime_unchanged = $true
        score_based_branching = $false
        secret_values_persisted = $false
    })
}

function Read-JsonMetadata([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw ('Required metadata missing: ' + $Path) }
    return Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json
}

function Assert-Sha([string]$Path, [string]$Expected) {
    if ($Expected -cnotmatch '^[0-9a-f]{64}$' -or -not (Test-Path -LiteralPath $Path -PathType Leaf) -or
        (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() -cne $Expected) {
        throw ('Metadata/artifact hash drift: ' + $Path)
    }
}

function Assert-Boolean($Value, [bool]$Expected, [string]$Name) {
    if ($Value -isnot [bool] -or $Value -ne $Expected) { throw ('Required boolean metadata failed: ' + $Name) }
}

function Assert-ResumptionMetadata($Metadata, [string]$Name) {
    if ($Metadata.classification -cne $resumeClassification -or
        $Metadata.original_fresh_attempt -cne 'live_baseline_r5_20261020_b' -or
        $Metadata.origin_date -cne '2026-10-20' -or $Metadata.resume_date -cne '2026-10-21' -or
        $Metadata.provenance_basis -cne $provenanceBasis -or
        $Metadata.original_attempt_zero_gold_read_evidence -cne $originalIsolationBasis -or
        $Metadata.gold_content_reads_observed_in_resume_process -ne 0) {
        throw ('Resumption origin/provenance metadata failed: ' + $Name)
    }
    Assert-Boolean $Metadata.resumed_from_same_fresh_attempt $true "$Name.resumed_from_same_fresh_attempt"
    Assert-Boolean $Metadata.embeddings_executed_in_resume_process $false "$Name.embeddings_executed_in_resume_process"
    Assert-Boolean $Metadata.new_generation_executed_in_resume_process $true "$Name.new_generation_executed_in_resume_process"
    Assert-Boolean $Metadata.cached_historical_final_predictions_used $false "$Name.cached_historical_final_predictions_used"
    Assert-Boolean $Metadata.audit_gaps.original_runtime_event_log_missing $true "$Name.original_runtime_event_log_missing"
    Assert-Boolean $Metadata.audit_gaps.original_checkpoint_hashes_at_write_missing $true "$Name.original_checkpoint_hashes_at_write_missing"
}

function Assert-CheckpointReceipt($Checkpoint) {
    if ($Checkpoint.status -cne 'CHECKPOINT_VALIDATED_FOR_RESUMPTION' -or
        $Checkpoint.schema_version -cne 'checkpoint_resumption_verification_r5_v2' -or
        $Checkpoint.source_attempt -cne $linuxSourceAttempt -or
        $Checkpoint.original_implementation_pin_count -ne 35 -or $Checkpoint.original_dependency_pin_count -lt 1 -or
        $Checkpoint.audit_scope -cne 'THIS_OFFLINE_VERIFIER_ONLY_NOT_RECOVERED_PRECRASH_EVENTS' -or
        $Checkpoint.original_runtime_isolation_evidence -cne 'PINNED_ORIGINAL_GUARD_CALLGRAPH_AND_PERSISTED_DECLARATIONS_ONLY' -or
        $Checkpoint.gold_content_reads_in_verifier -ne 0 -or $Checkpoint.fpt_content_reads_in_verifier -ne 0 -or
        $Checkpoint.external_network_calls_in_verifier -ne 0 -or @($Checkpoint.checkpoint_files.PSObject.Properties).Count -ne 60 -or
        ((@($Checkpoint.datasets.PSObject.Properties.Name) | Sort-Object) -join ',') -cne 'acb_dev2,sawaco_dev') {
        throw 'Checkpoint verification metadata/schema/scope failed.'
    }
    $bootstrap = $Checkpoint.runtime_bootstrap
    $allocations = $bootstrap.socket_allocation_audit_events
    $binds = $bootstrap.loopback_bind_audit_events
    if ($bootstrap.scope -cne 'TIKTOKEN_IMPORT_ONLY' -or
        $bootstrap.probe_policy -cne 'EXACT_URLLIB3_HAS_IPV6_AF_INET6_STREAM_LOOPBACK_EPHEMERAL_ONLY' -or
        ($allocations -isnot [int] -and $allocations -isnot [long]) -or $allocations -lt 0 -or $allocations -gt 1 -or
        ($binds -isnot [int] -and $binds -isnot [long]) -or $binds -lt 0 -or $binds -gt $allocations -or
        $bootstrap.external_connect_dns_send_audit_events -ne 0 -or @($bootstrap.denied_events).Count -ne 0 -or
        @($bootstrap.events).Count -ne ($allocations + $binds) -or
        $Checkpoint.socket_audit_events_in_verifier -ne ($allocations + $binds)) {
        throw 'Checkpoint runtime bootstrap policy/audit counters failed.'
    }
    foreach ($name in @('original_implementation_pins_verified', 'original_dependency_pins_verified', 'checkpoint_hashes_are_seal_now_only')) {
        Assert-Boolean $Checkpoint.$name $true "checkpoint.$name"
    }
    foreach ($name in @('checkpoint_hashes_sealed_before_interruption', 'original_runtime_eventlog_available',
            'original_fresh_runtime_recertified', 'fresh_embeddings_executed_in_verifier', 'accuracy_evaluated',
            'partial_generation_outputs_consumed', 'historical_prediction_content_consumed')) {
        Assert-Boolean $Checkpoint.$name $false "checkpoint.$name"
    }
    foreach ($dataset in @('sawaco_dev', 'acb_dev2')) {
        $proof = $Checkpoint.datasets.$dataset
        $expectedC1 = if ($dataset -ceq 'sawaco_dev') { 137 } else { 426 }
        if ($proof.qa_count -ne 50 -or @($proof.qa_ids).Count -ne 50 -or
            @($proof.qa_ids | Sort-Object -Unique).Count -ne 50 -or $proof.c1_chunk_count -ne $expectedC1) {
            throw 'Checkpoint dataset identities/counts failed.'
        }
        foreach ($name in @('upstream_exact', 'atomic_candidates_exact', 'bm25_top20_exact',
                'raw_rrf_exact_from_saved_dense', 's2_rrf_exact_from_saved_base_scores', 'downstream_and_prompts_exact',
                'original_runtime_fresh_embedding_declaration')) {
            Assert-Boolean $proof.$name $true "checkpoint.$dataset.$name"
        }
        Assert-Boolean $proof.fresh_embeddings_recomputed_by_verifier $false "checkpoint.$dataset.fresh_embeddings_recomputed_by_verifier"
    }
}

function Assert-ArtifactPins([string]$Run, $Artifacts) {
    $prefix = [System.IO.Path]::GetFullPath($Run).TrimEnd('\') + '\'
    if (@($Artifacts.PSObject.Properties).Count -eq 0) { throw 'Artifact pins missing.' }
    foreach ($property in $Artifacts.PSObject.Properties) {
        $relative = $property.Name
        $path = [System.IO.Path]::GetFullPath((Join-Path $Run $relative))
        if ([System.IO.Path]::IsPathRooted($relative) -or
            -not $path.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase) -or
            $relative -match '(^|[\\/])(qa_gold[^\\/]*|[^\\/]*fpt[^\\/]*|\.env)([\\/]|$)') {
            throw 'Artifact metadata boundary escape.'
        }
        Assert-Sha $path $property.Value.sha256
        if ((Get-Item -LiteralPath $path).Length -ne $property.Value.size_bytes) { throw 'Artifact size drift.' }
    }
}

function Assert-BaselineLock {
    if (Test-Path -LiteralPath (Join-Path $baseline 'failure.json')) { throw 'Baseline failure receipt exists.' }
    $lock = Read-JsonMetadata (Join-Path $baseline 'prediction_lock.json')
    Assert-Boolean $lock.PREDICTIONS_LOCKED $true 'baseline.PREDICTIONS_LOCKED'
    Assert-Boolean $lock.fresh_live_baseline $true 'baseline.fresh_live_baseline_original_origin'
    Assert-Boolean $lock.gemini_generation_complete $true 'baseline.gemini_generation_complete'
    if ($lock.gold_reads_before_lock -ne 0 -or $lock.qa_count -ne 100 -or @($lock.predictions).Count -ne 2 -or
        ((@($lock.predictions.dataset) | Sort-Object) -join ',') -cne 'acb_dev2,sawaco_dev') {
        throw 'Baseline joint lock/count/dataset matrix failed.'
    }
    Assert-Sha (Join-Path $baseline 'preregistration.json') $lock.preregistration_sha256
    Assert-Sha (Join-Path $baseline 'access_log.json') $lock.access_log_sha256
    $prereg = Read-JsonMetadata (Join-Path $baseline 'preregistration.json')
    $access = Read-JsonMetadata (Join-Path $baseline 'access_log.json')
    Assert-ResumptionMetadata $lock 'lock'
    Assert-ResumptionMetadata $prereg 'preregistration'
    Assert-ResumptionMetadata $access 'access_log'
    if ($access.gold_content_reads -ne 0 -or $access.fpt_content_reads -ne 0 -or @($access.denied_events).Count -ne 0) {
        throw 'Baseline access receipt failed.'
    }
    Assert-Boolean $access.old_predictions_used_for_inference $false 'baseline.old_predictions_used_for_inference'
    $checkpoint = Read-JsonMetadata (Join-Path $baseline 'checkpoint_receipt.json')
    Assert-Sha (Join-Path $baseline 'checkpoint_receipt.json') $prereg.checkpoint_receipt_sha256
    Assert-CheckpointReceipt $checkpoint
    foreach ($relative in @('checkpoint_receipt.json', 'checkpoint_reader_events.json', 'README.md', 'context_addendum.md')) {
        if ($null -eq $lock.attempt_artifacts.PSObject.Properties[$relative]) { throw ('Missing locked resumption context: ' + $relative) }
    }
    Assert-ArtifactPins $baseline $lock.attempt_artifacts
    foreach ($property in $checkpoint.checkpoint_files.PSObject.Properties) {
        $copy = $lock.attempt_artifacts.PSObject.Properties[$property.Name]
        if ($null -eq $copy -or $copy.Value.sha256 -cne $property.Value.sha256 -or
            $copy.Value.size_bytes -ne $property.Value.size_bytes) { throw 'Copied checkpoint differs from sealed original.' }
    }
    foreach ($item in $lock.predictions) {
        if ($item.qa_count -ne 50 -or @($item.qa_ids).Count -ne 50 -or
            @($item.qa_ids | Sort-Object -Unique).Count -ne 50 -or $item.arm -cne 'full_v1_live' -or
            $item.path -cne "$linuxBaseline/$($item.dataset)/predictions.jsonl" -or
            $item.runtime_path -cne "$linuxBaseline/$($item.dataset)/prediction_runtime.json") {
            throw 'Baseline prediction identity/count/path contract failed.'
        }
        if (($item.qa_ids -join '|') -cne ($checkpoint.datasets.($item.dataset).qa_ids -join '|')) {
            throw 'Baseline generated QA order differs from the validated checkpoint.'
        }
        Assert-Sha (Join-Path $baseline "$($item.dataset)\predictions.jsonl") $item.sha256
        Assert-Sha (Join-Path $baseline "$($item.dataset)\prediction_runtime.json") $item.runtime_sha256
    }
    return [pscustomobject]@{ status = 'PASS_RESUMED_BASELINE_LOCK_AND_CONTEXT'; qa_count = 100;
        classification = $resumeClassification; original_fresh_attempt = 'live_baseline_r5_20261020_b';
        resumed_from_same_fresh_attempt = $true; embeddings_executed_in_resume_process = $false;
        new_generation_executed_in_resume_process = $true; original_audit_gaps_explicitly_accepted = $true;
        checkpoint_receipt_sha256 = $prereg.checkpoint_receipt_sha256;
        runtime_bootstrap_scope = $checkpoint.runtime_bootstrap.scope;
        runtime_socket_allocation_audit_events = $checkpoint.runtime_bootstrap.socket_allocation_audit_events;
        runtime_loopback_bind_audit_events = $checkpoint.runtime_bootstrap.loopback_bind_audit_events;
        external_network_calls_in_verifier = $checkpoint.external_network_calls_in_verifier;
        prediction_lock_sha256 = (Get-FileHash -LiteralPath (Join-Path $baseline 'prediction_lock.json') -Algorithm SHA256).Hash.ToLowerInvariant();
        content_and_order_validation_delegated_to_pinned_python_evaluator = $true }
}

function Assert-Summary([string]$Run, [string]$ExpectedStatus, [int]$ExpectedSets) {
    $summary = Read-JsonMetadata (Join-Path $Run 'evaluation\summary.json')
    if ($summary.status -cne $ExpectedStatus -or @($summary.results).Count -ne $ExpectedSets -or
        $summary.gold_reads_before_lock -ne 0 -or $summary.fpt_content_reads -ne 0 -or
        $summary.evaluation_network_calls -ne 0 -or $summary.gold_modified -ne $false -or
        $summary.frozen_v1_modified -ne $false -or $summary.service_promoted -ne $false) {
        throw 'Post-lock evaluation operational status failed.'
    }
    return [pscustomobject]@{ status = $summary.status; result_sets = @($summary.results).Count; accuracy_read_for_branching = $false }
}

function ConvertTo-NativeArgument([string]$Argument) {
    if ($Argument -match '[\s"]') { return '"' + $Argument.Replace('"', '\"') + '"' }
    return $Argument
}

function Invoke-Stage($Stage) {
    if ($null -ne $script:activeChild) { throw 'STOP_CONCURRENT_CHILD: only one pipeline child is permitted.' }
    $null = Assert-Pins
    $stdout = Join-Path $operational ($Stage.name + '.stdout.log')
    $stderr = Join-Path $operational ($Stage.name + '.stderr.log')
    if ((Test-Path -LiteralPath $stdout) -or (Test-Path -LiteralPath $stderr)) { throw 'Stage log already exists.' }
    $argv = @($Stage.arguments | ForEach-Object { ConvertTo-NativeArgument ([string]$_) }) -join ' '
    $process = Start-Process -FilePath $Stage.executable -ArgumentList $argv -WindowStyle Hidden -PassThru `
        -WorkingDirectory $own -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    $script:activeChild = $process
    Write-Receipt ($Stage.name + '_started') @{ windows_pid = $process.Id; executable = $Stage.executable;
        arguments = $Stage.arguments; stdout = $stdout; stderr = $stderr }
    try {
        $process.WaitForExit()
        $process.Refresh()
        $exitCode = $process.ExitCode
    } finally { $script:activeChild = $null }
    Write-Receipt ($Stage.name + '_finished') @{ exit_code = $exitCode; stdout = $stdout; stderr = $stderr }
    if ($exitCode -ne 0) { throw ('STOP_CHILD_FAILED: ' + $Stage.name + ', exit=' + $exitCode) }
    $null = Assert-Pins
}

$null = Assert-Pins
if (-not (Test-Path -LiteralPath $sourceAttempt -PathType Container)) { throw 'Original fresh attempt is missing.' }
foreach ($destination in @($operational, $baseline, $behavior, $preflight, $upgrade, $xmlWindows)) {
    if (Test-Path -LiteralPath $destination) { throw ('Append-only destination already exists: ' + $destination) }
}
$null = New-Item -ItemType Directory -Path $operational
try {
    Write-Receipt 'coordinator_started' @{ coordinator_windows_pid = $PID; source_attempt = $sourceAttempt;
        baseline_run = $baseline; stage_order = @($stages.name); source_pins = @(Get-PinChecks);
        coordinator_source_sha256 = (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash.ToLowerInvariant();
        supplied_expected_hashes_are_not_discovered_from_actual = $true; max_concurrent_children = 1;
        original_runtime_event_log_missing_accepted = $true; original_checkpoint_hashes_at_write_missing_accepted = $true;
        original_isolation_evidence_is_pinned_control_flow_not_recovered_events = $true }
    Invoke-Stage ($stages | Where-Object { $_.name -eq 'resume_baseline' })
    Write-Receipt 'resumed_baseline_lock_verified' (Assert-BaselineLock)
    Invoke-Stage ($stages | Where-Object { $_.name -eq 'behavior_audit' })
    $behaviorSummary = Read-JsonMetadata (Join-Path $behavior 'summary.json')
    if ($behaviorSummary.status -cne 'POST_LOCK_BEHAVIOR_AUDIT_COMPLETE_NOT_ACCURACY' -or
        $behaviorSummary.gold_reads -ne 0 -or $behaviorSummary.fpt_reads -ne 0 -or
        $behaviorSummary.network_calls -ne 0 -or $behaviorSummary.predictions_modified -ne $false) {
        throw 'Behavior audit operational status failed.'
    }
    Write-Receipt 'behavior_audit_complete' @{ status = $behaviorSummary.status; comparison_is_accuracy_against_gold = $false }
    Invoke-Stage ($stages | Where-Object { $_.name -eq 'evaluate_baseline' })
    Write-Receipt 'baseline_measured' (Assert-Summary $baseline 'LIVE_BASELINE_R5_DEV_MEASURED_NOT_PRODUCTION_ACCEPTED' 2)
    Invoke-Stage ($stages | Where-Object { $_.name -eq 'r5_preflight' })
    $preflightReceipt = Read-JsonMetadata (Join-Path $preflight 'preflight.json')
    if ($preflightReceipt.status -cne 'R5_PREFLIGHT_ONLY_NOT_INFERENCE' -or
        $preflightReceipt.result_sets_planned -ne 12 -or $preflightReceipt.model_calls -ne 0) { throw 'R5 preflight failed.' }
    Invoke-Stage ($stages | Where-Object { $_.name -eq 'r5_predict' })
    $r5Lock = Read-JsonMetadata (Join-Path $upgrade 'prediction_lock.json')
    if ((Test-Path -LiteralPath (Join-Path $upgrade 'failure.json')) -or
        $r5Lock.PREDICTIONS_LOCKED -ne $true -or $r5Lock.gold_reads_before_lock -ne 0 -or
        @($r5Lock.predictions).Count -ne 12 -or $r5Lock.fpt_content_reads -ne 0) { throw 'R5 joint prediction lock failed.' }
    Assert-ArtifactPins $upgrade $r5Lock.attempt_artifacts
    Invoke-Stage ($stages | Where-Object { $_.name -eq 'evaluate_r5' })
    Write-Receipt 'r5_measured' (Assert-Summary $upgrade 'CAPABILITY_R5_DEV_MEASURED_NOT_PRODUCTION_ACCEPTED' 12)
    Invoke-Stage ($stages | Where-Object { $_.name -eq 'pytest_v11' })
    if (-not (Test-Path -LiteralPath $xmlWindows -PathType Leaf)) { throw 'Full-suite XML receipt missing.' }
    $testXml = [xml](Get-Content -LiteralPath $xmlWindows -Raw -Encoding UTF8)
    $testSuites = @($testXml.SelectNodes('//testsuite'))
    if ($testSuites.Count -eq 0 -or @($testSuites | Where-Object {
            [int]$_.failures -ne 0 -or [int]$_.errors -ne 0 -or [int]$_.tests -lt 1 }).Count -ne 0) {
        throw 'Full-suite XML does not report a completed passing suite.'
    }
    Write-Receipt 'continuation_complete' @{ status = 'R5_RESUMPTION_MEASURED_TESTED_NOT_PRODUCTION_ACCEPTED';
        source_attempt = $sourceAttempt; baseline_run = $baseline; r5_run = $upgrade; behavior_audit = $behavior;
        test_xml = $xml; service_promoted = $false }
} catch {
    Write-Receipt 'continuation_stopped' @{ status = 'STOPPED_NO_AUTOMATIC_REPAIR'; error_type = $_.Exception.GetType().FullName;
        operational_error = $_.Exception.Message; service_promoted = $false; raw_child_stderr_dumped = $false }
    throw
}
