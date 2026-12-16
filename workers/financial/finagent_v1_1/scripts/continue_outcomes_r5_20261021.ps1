[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{64}$')][string]$OutcomeRunnerSha256,
    [Parameter(Mandatory = $true)][ValidatePattern('^[0-9a-f]{64}$')][string]$ReferenceAdapterSha256,
    [switch]$PlanOnly
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$PSDefaultParameterValues = @{'Out-File:Encoding' = 'utf8'}
$own = 'D:\experiments\finagent_v1_1'
$linux = '/mnt/d/experiments/finagent_v1_1'
$project = '/mnt/d/experiments'
$baseline = "$linux/runs/live_baseline_r5_outcomes_20261021_a"
$r5 = "$linux/runs/capability_r5_outcomes_20261021_a"
$preflight = "$linux/runs/capability_r5_preflight_outcomes_20261021_a"
$operational = Join-Path $own 'runs\continuation_r5_outcomes_20261021_a'
$heavy = "$project/finagent_final/.venv/bin/python"
$light = "$linux/.venv/bin/python"
$pins = @(
    @{ name = 'scripts\continue_baseline_outcomes_r5.py'; sha256 = $OutcomeRunnerSha256 },
    @{ name = 'scripts\r5_outcome_reference_addendum.py'; sha256 = $ReferenceAdapterSha256 },
    @{ name = 'scripts\run_capability_r5.py'; sha256 = '562e189cafc70ef4196d83d3fec50e5e97acc7d46609146c82f57611b283699b' },
    @{ name = 'scripts\evaluate_capability_r5.py'; sha256 = '336a9aee2a6120b80996cfbf73b2bb38c4cbd9b6714507bdd8c448fe3176e55f' },
    @{ name = 'scripts\evaluate_live_baseline_r5.py'; sha256 = '12d7dee494e69ce6359a0323e883d909d876fa5db10eb231904dcf0033178e79' },
    @{ name = 'configs\capability_r5.json'; sha256 = '09adace313c7b08159ec915a6d4dc127c2ca2c11e86320ed84523f5745b0afcb' }
)
function Get-Checks {
    @(foreach ($pin in $pins) {
        $path = Join-Path $own $pin.name
        $actual = if (Test-Path -LiteralPath $path -PathType Leaf) {
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        } else { $null }
        [pscustomobject]@{ path = $path; expected = $pin.sha256; actual = $actual; passed = ($actual -ceq $pin.sha256) }
    })
}
function Assert-Pins {
    if (@(Get-Checks | Where-Object { -not $_.passed }).Count -ne 0) { throw 'STOP_REVIEWED_SOURCE_HASH_DRIFT' }
}
function Wsl-Arguments([string]$Python, [string[]]$Tail) {
    @('-d', 'FinAgentFinalV1', '--exec', '/usr/bin/env', "PYTHONPATH=$linux/src", $Python, '-u', '-B') + $Tail
}
$stages = @(
    [pscustomobject]@{ name = 'baseline_outcomes'; arguments = @(Wsl-Arguments $heavy @(
        "$linux/scripts/continue_baseline_outcomes_r5.py", '--source-attempt', "$linux/runs/live_baseline_r5_20261020_b",
        '--failed-resume-attempt', "$linux/runs/live_baseline_r5_resume_20261021_a", '--output', $baseline)) },
    [pscustomobject]@{ name = 'evaluate_baseline'; arguments = @(Wsl-Arguments $heavy @(
        "$linux/scripts/evaluate_live_baseline_r5.py", '--project-root', $project, '--output', $baseline)) },
    [pscustomobject]@{ name = 'r5_preflight'; arguments = @(Wsl-Arguments $heavy @(
        "$linux/scripts/r5_outcome_reference_addendum.py", '--project-root', $project, '--stage', 'preflight',
        '--baseline', $baseline, '--output', $preflight)) },
    [pscustomobject]@{ name = 'r5_predict'; arguments = @(Wsl-Arguments $heavy @(
        "$linux/scripts/r5_outcome_reference_addendum.py", '--project-root', $project, '--stage', 'predict',
        '--baseline', $baseline, '--output', $r5)) },
    [pscustomobject]@{ name = 'evaluate_r5'; arguments = @(Wsl-Arguments $heavy @(
        "$linux/scripts/r5_outcome_reference_addendum.py", '--project-root', $project, '--stage', 'evaluate',
        '--baseline', $baseline, '--output', $r5)) },
    [pscustomobject]@{ name = 'pytest_v11'; arguments = @(Wsl-Arguments $light @('-m', 'pytest', "$linux/tests", '-q',
        '--capture=sys', "--basetemp=$linux/.runtime_cache/pytest_outcomes_full_20261021_a",
        "--junitxml=$linux/runs/tests_outcomes_full_20261021_a.xml")) }
)
if ($PlanOnly) {
    $checks = @(Get-Checks)
    [pscustomobject]@{ classification = 'PLAN_ONLY_NO_CHILDREN'; processes_started = 0; stages = $stages;
        pins = $checks; all_pins_match = (@($checks | Where-Object { -not $_.passed }).Count -eq 0);
        scientific_parameters_unchanged = $true; failures_retained = $true; score_based_branching = $false } | ConvertTo-Json -Depth 12
    return
}
function Write-NewJson([string]$Path, $Value) {
    $bytes = [System.Text.Encoding]::UTF8.GetBytes(($Value | ConvertTo-Json -Depth 25) + "`n")
    $handle = [System.IO.File]::Open($Path, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write)
    try { $handle.Write($bytes, 0, $bytes.Length) } finally { $handle.Dispose() }
}
function Invoke-CheckedNative([string]$Executable, [string[]]$Arguments, [string]$Stdout, [string]$Stderr) {
    if ((Test-Path -LiteralPath $Stdout) -or (Test-Path -LiteralPath $Stderr)) { throw 'APPEND_ONLY_LOG_EXISTS' }
    $previous = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $Executable @Arguments 1> $Stdout 2> $Stderr
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $previous }
    if ($null -eq $code) { throw 'NATIVE_EXIT_CODE_UNAVAILABLE' }
    return [int]$code
}
function Read-Metadata([string]$Path) { Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json }
function Assert-StageOutput([string]$Name) {
    $baseWindows = Join-Path $own 'runs\live_baseline_r5_outcomes_20261021_a'
    $r5Windows = Join-Path $own 'runs\capability_r5_outcomes_20261021_a'
    if ($Name -eq 'baseline_outcomes') {
        $lock = Read-Metadata (Join-Path $baseWindows 'prediction_lock.json')
        if ($lock.PREDICTIONS_LOCKED -ne $true -or $lock.qa_count -ne 100 -or $lock.gold_reads_before_lock -ne 0 -or
            $lock.generation_outcomes_materialized -ne $true -or @($lock.predictions).Count -ne 2 -or
            (Test-Path -LiteralPath (Join-Path $baseWindows 'failure.json'))) { throw 'OUTCOME_JOINT_LOCK_MISSING' }
    } elseif ($Name -eq 'evaluate_baseline' -or $Name -eq 'evaluate_r5') {
        $run = if ($Name -eq 'evaluate_baseline') { $baseWindows } else { $r5Windows }
        $count = if ($Name -eq 'evaluate_baseline') { 2 } else { 12 }
        $summary = Read-Metadata (Join-Path $run 'evaluation\summary.json')
        if (@($summary.results).Count -ne $count -or $summary.gold_reads_before_lock -ne 0 -or
            $summary.fpt_content_reads -ne 0 -or $summary.evaluation_network_calls -ne 0 -or
            $summary.gold_modified -ne $false -or $summary.frozen_v1_modified -ne $false -or
            $summary.service_promoted -ne $false) { throw 'EVALUATION_OPERATIONAL_GATE_FAILED' }
    } elseif ($Name -eq 'r5_preflight') {
        $receipt = Read-Metadata (Join-Path $own 'runs\capability_r5_preflight_outcomes_20261021_a\preflight.json')
        if ($receipt.status -cne 'R5_PREFLIGHT_ONLY_NOT_INFERENCE' -or $receipt.result_sets_planned -ne 12 -or
            $receipt.model_calls -ne 0) { throw 'R5_PREFLIGHT_FAILED' }
    } elseif ($Name -eq 'r5_predict') {
        $lock = Read-Metadata (Join-Path $r5Windows 'prediction_lock.json')
        if ($lock.PREDICTIONS_LOCKED -ne $true -or @($lock.predictions).Count -ne 12 -or
            $lock.gold_reads_before_lock -ne 0 -or $lock.fpt_content_reads -ne 0 -or
            (Test-Path -LiteralPath (Join-Path $r5Windows 'failure.json'))) { throw 'R5_JOINT_LOCK_MISSING' }
    } elseif ($Name -eq 'pytest_v11') {
        $xml = [xml](Get-Content -LiteralPath (Join-Path $own 'runs\tests_outcomes_full_20261021_a.xml') -Raw -Encoding UTF8)
        $suites = @($xml.SelectNodes('//testsuite'))
        if ($suites.Count -eq 0 -or @($suites | Where-Object {
            [int]$_.failures -ne 0 -or [int]$_.errors -ne 0 -or [int]$_.tests -lt 1 }).Count -ne 0) { throw 'FULL_TEST_SUITE_NOT_GREEN' }
    }
}
Assert-Pins
foreach ($relative in @('runs\continuation_r5_outcomes_20261021_a', 'runs\live_baseline_r5_outcomes_20261021_a',
        'runs\capability_r5_outcomes_20261021_a', 'runs\capability_r5_preflight_outcomes_20261021_a',
        'runs\tests_outcomes_full_20261021_a.xml')) {
    if (Test-Path -LiteralPath (Join-Path $own $relative)) { throw ('APPEND_ONLY_DESTINATION_EXISTS: ' + $relative) }
}
$null = New-Item -ItemType Directory -Path $operational
Write-NewJson (Join-Path $operational 'coordinator_started.json') @{
    timestamp_utc = [DateTime]::UtcNow.ToString('o'); stage_order = @($stages.name); source_pins = @(Get-Checks);
    human_approval = 'HUMAN_APPROVED_PRE_GOLD_OUTCOME_COLLECTION'; no_selective_retry = $true; score_based_branching = $false;
    coordinator_sha256 = (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash.ToLowerInvariant();
    separate_behavior_audit = 'NOT_RUN_SUCCESS_ONLY_GATE_INCOMPATIBLE_INTEGRATED_BASELINE_RECORDED_PARITY_RETAINED'
}
try {
    foreach ($stage in $stages) {
        Assert-Pins
        Write-NewJson (Join-Path $operational ($stage.name + '_started.json')) @{
            timestamp_utc = [DateTime]::UtcNow.ToString('o'); arguments = $stage.arguments }
        $exit = Invoke-CheckedNative 'wsl.exe' $stage.arguments (Join-Path $operational ($stage.name + '.stdout.log')) (Join-Path $operational ($stage.name + '.stderr.log'))
        Write-NewJson (Join-Path $operational ($stage.name + '_finished.json')) @{
            timestamp_utc = [DateTime]::UtcNow.ToString('o'); exit_code = $exit }
        if ($exit -ne 0) { throw ('CHILD_FAILED: ' + $stage.name) }
        Assert-Pins
        Assert-StageOutput $stage.name
    }
    Write-NewJson (Join-Path $operational 'continuation_complete.json') @{
        timestamp_utc = [DateTime]::UtcNow.ToString('o'); status = 'R5_OUTCOMES_MEASURED_TESTED_NOT_PRODUCTION_ACCEPTED';
        service_promoted = $false; failures_retained = $true; score_based_branching = $false }
} catch {
    Write-NewJson (Join-Path $operational 'continuation_stopped.json') @{
        timestamp_utc = [DateTime]::UtcNow.ToString('o'); status = 'STOPPED_NO_AUTOMATIC_REPAIR';
        error_type = $_.Exception.GetType().FullName; error_message_persisted = $false; service_promoted = $false }
    throw
}
