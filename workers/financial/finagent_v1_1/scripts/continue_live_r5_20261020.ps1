[CmdletBinding()]
param(
    [switch]$PlanOnly,
    [ValidateRange(1, 3600)]
    [int]$PollSeconds = 30
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$project = 'D:\experiments'
$own = Join-Path $project 'finagent_v1_1'
$baseline = Join-Path $own 'runs\live_baseline_r5_20261020_b'
$operational = Join-Path $own 'runs\continuation_r5_20261020_a'
$upgrade = Join-Path $own 'runs\capability_r5_20261020_a'
$preflight = Join-Path $own 'runs\capability_r5_preflight_20261020_a'
$baselinePid = 14520
$linuxProject = '/mnt/d/experiments'
$linuxOwn = "$linuxProject/finagent_v1_1"
$linuxBaseline = "$linuxOwn/runs/live_baseline_r5_20261020_b"
$linuxUpgrade = "$linuxOwn/runs/capability_r5_20261020_a"
$linuxPreflight = "$linuxOwn/runs/capability_r5_preflight_20261020_a"
$heavyPython = "$linuxProject/finagent_final/.venv/bin/python"
$lightPython = "$linuxOwn/.venv/bin/python"
$xml = "$linuxOwn/runs/tests_live_r5_continuation_20261020_a.xml"
$sourcePins = @(
    @{ relative = 'scripts\run_capability_r5.py'; expected = '562e189cafc70ef4196d83d3fec50e5e97acc7d46609146c82f57611b283699b' },
    @{ relative = 'scripts\evaluate_capability_r5.py'; expected = '336a9aee2a6120b80996cfbf73b2bb38c4cbd9b6714507bdd8c448fe3176e55f' },
    @{ relative = 'configs\capability_r5.json'; expected = '09adace313c7b08159ec915a6d4dc127c2ca2c11e86320ed84523f5745b0afcb' }
)

function Get-PinChecks {
    $checks = foreach ($pin in $sourcePins) {
        $path = Join-Path $own $pin.relative
        $actual = if (Test-Path -LiteralPath $path -PathType Leaf) {
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        } else { $null }
        [pscustomobject]@{ path = $path; expected = $pin.expected; actual = $actual; passed = ($actual -ceq $pin.expected) }
    }
    return @($checks)
}

function Assert-Pins {
    $checks = @(Get-PinChecks)
    if (@($checks | Where-Object { -not $_.passed }).Count -ne 0) {
        throw 'STOP_IMPLEMENTATION_HASH_DRIFT: expected hashes are immutable.'
    }
    return $checks
}

function Get-WslArguments([string]$Python, [string[]]$Tail) {
    return @('-d', 'FinAgentFinalV1', '--exec', '/usr/bin/env', "PYTHONPATH=$linuxOwn/src", $Python, '-u', '-B') + $Tail
}

$stages = @(
    [pscustomobject]@{ name = 'wait_baseline'; executable = $null; arguments = @(); mode = 'WAIT_EXISTING_PROCESS_ONLY' },
    [pscustomobject]@{ name = 'verify_baseline_lock'; executable = $null; arguments = @(); mode = 'LOCK_METADATA_ONLY' },
    [pscustomobject]@{ name = 'evaluate_baseline'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $heavyPython @(
        "$linuxOwn/scripts/evaluate_live_baseline_r5.py", '--project-root', $linuxProject, '--output', $linuxBaseline)); mode = 'POST_LOCK_EVALUATION' },
    [pscustomobject]@{ name = 'r5_preflight'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $heavyPython @(
        "$linuxOwn/scripts/run_capability_r5.py", '--project-root', $linuxProject, '--stage', 'preflight',
        '--baseline', $linuxBaseline, '--output', $linuxPreflight)); mode = 'NO_MODEL_CALLS' },
    [pscustomobject]@{ name = 'r5_predict'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $heavyPython @(
        "$linuxOwn/scripts/run_capability_r5.py", '--project-root', $linuxProject, '--stage', 'predict',
        '--baseline', $linuxBaseline, '--output', $linuxUpgrade)); mode = 'NEW_LIVE_PREDICTIONS_NO_GOLD' },
    [pscustomobject]@{ name = 'evaluate_r5'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $heavyPython @(
        "$linuxOwn/scripts/evaluate_capability_r5.py", '--project-root', $linuxProject, '--output', $linuxUpgrade)); mode = 'POST_JOINT_LOCK_EVALUATION' },
    [pscustomobject]@{ name = 'pytest_v11'; executable = 'wsl.exe'; arguments = @(Get-WslArguments $lightPython @(
        '-m', 'pytest', "$linuxOwn/tests", '-q', '--capture=sys',
        "--basetemp=$linuxOwn/.runtime_cache/pytest_live_r5_continuation_20261020_a", "--junitxml=$xml")); mode = 'AFTER_ALL_GPU_WORKLOADS' }
)

if ($PlanOnly) {
    [pscustomobject]@{
        classification = 'PLAN_ONLY_NO_INFERENCE_NETWORK_OR_GOLD'
        baseline_windows_pid = $baselinePid
        baseline_run = $baseline
        operational_directory = $operational
        source_pins = @(Get-PinChecks)
        stages = $stages
        source_package_runtime_unchanged = $true
        purpose = 'Persistent orchestration only; no parameter, prompt, rule or expected hash changes.'
        score_based_branching = $false
        processes_started = 0
    } | ConvertTo-Json -Depth 12
    return
}

function Write-NewJson([string]$Path, $Value) {
    $bytes = [System.Text.Encoding]::UTF8.GetBytes(($Value | ConvertTo-Json -Depth 20) + "`n")
    $stream = [System.IO.File]::Open($Path, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write)
    try { $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Dispose() }
}

function Write-Receipt([string]$Name, $Details) {
    Write-NewJson (Join-Path $operational ($Name + '.json')) ([ordered]@{
        timestamp_utc = [DateTime]::UtcNow.ToString('o')
        stage = $Name
        details = $Details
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
    if ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() -cne $Expected) {
        throw ('Metadata hash drift: ' + $Path)
    }
}

function Assert-BaselineLock {
    if (Test-Path -LiteralPath (Join-Path $baseline 'failure.json')) { throw 'Baseline failure receipt exists.' }
    $lock = Read-JsonMetadata (Join-Path $baseline 'prediction_lock.json')
    if ($lock.PREDICTIONS_LOCKED -ne $true -or $lock.fresh_live_baseline -ne $true -or
        $lock.gemini_generation_complete -ne $true -or $lock.gold_reads_before_lock -ne 0 -or
        $lock.qa_count -ne 100 -or @($lock.predictions).Count -ne 2) { throw 'Baseline joint lock incomplete or contaminated.' }
    if (((@($lock.predictions.dataset) | Sort-Object) -join ',') -cne 'acb_dev2,sawaco_dev') {
        throw 'Baseline dataset matrix changed.'
    }
    foreach ($item in $lock.predictions) {
        if ($item.qa_count -ne 50 -or @($item.qa_ids).Count -ne 50 -or
            @($item.qa_ids | Sort-Object -Unique).Count -ne 50 -or $item.arm -ne 'full_v1_live') {
            throw 'Baseline prediction identity/count contract failed.'
        }
        $expectedPath = "$linuxBaseline/$($item.dataset)/predictions.jsonl"
        $expectedRuntime = "$linuxBaseline/$($item.dataset)/prediction_runtime.json"
        if ($item.path -cne $expectedPath -or $item.runtime_path -cne $expectedRuntime) {
            throw 'Baseline lock aliases a noncanonical path.'
        }
    }
    Assert-Sha (Join-Path $baseline 'preregistration.json') $lock.preregistration_sha256
    Assert-Sha (Join-Path $baseline 'access_log.json') $lock.access_log_sha256
    $access = Read-JsonMetadata (Join-Path $baseline 'access_log.json')
    if ($access.gold_content_reads -ne 0 -or $access.fpt_content_reads -ne 0 -or
        $access.old_predictions_used_for_inference -ne $false -or @($access.denied_events).Count -ne 0) {
        throw 'Baseline access receipt is not clean.'
    }
    return [pscustomobject]@{ status = 'PASS_BASELINE_LOCK_METADATA'; qa_count = 100; datasets = @($lock.predictions.dataset);
        prediction_lock_sha256 = (Get-FileHash -LiteralPath (Join-Path $baseline 'prediction_lock.json') -Algorithm SHA256).Hash.ToLowerInvariant();
        content_hash_and_order_validation_delegated_to_pinned_python_evaluator = $true }
}

function Assert-Summary([string]$Run, [string]$ExpectedStatus, [int]$ExpectedSets) {
    $summary = Read-JsonMetadata (Join-Path $Run 'evaluation\summary.json')
    if ($summary.status -cne $ExpectedStatus -or @($summary.results).Count -ne $ExpectedSets -or
        $summary.gold_reads_before_lock -ne 0 -or $summary.fpt_content_reads -ne 0 -or
        $summary.evaluation_network_calls -ne 0 -or $summary.gold_modified -ne $false -or
        $summary.frozen_v1_modified -ne $false -or $summary.service_promoted -ne $false) {
        throw 'Post-lock evaluation operational status failed.'
    }
    return [pscustomobject]@{ status = $summary.status; result_sets = @($summary.results).Count;
        accuracy_read_for_branching = $false }
}

function ConvertTo-NativeArgument([string]$Argument) {
    if ($Argument -match '[\s"]') { return '"' + $Argument.Replace('"', '\"') + '"' }
    return $Argument
}

function Invoke-Stage($Stage) {
    $null = Assert-Pins
    $stdout = Join-Path $operational ($Stage.name + '.stdout.log')
    $stderr = Join-Path $operational ($Stage.name + '.stderr.log')
    if ((Test-Path -LiteralPath $stdout) -or (Test-Path -LiteralPath $stderr)) { throw 'Stage log already exists.' }
    $argv = @($Stage.arguments | ForEach-Object { ConvertTo-NativeArgument ([string]$_) }) -join ' '
    $process = Start-Process -FilePath $Stage.executable -ArgumentList $argv -WindowStyle Hidden -PassThru `
        -WorkingDirectory $own -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    Write-Receipt ($Stage.name + '_started') @{ windows_pid = $process.Id; executable = $Stage.executable;
        arguments = $Stage.arguments; stdout = $stdout; stderr = $stderr }
    $process.WaitForExit()
    $process.Refresh()
    Write-Receipt ($Stage.name + '_finished') @{ exit_code = $process.ExitCode; stdout = $stdout; stderr = $stderr }
    if ($process.ExitCode -ne 0) { throw ('STOP_CHILD_FAILED: ' + $Stage.name + ', exit=' + $process.ExitCode) }
}

$null = Assert-Pins
if (Test-Path -LiteralPath $operational) { throw 'Operational continuation directory already exists; never overwrite an attempt.' }
if ((Test-Path -LiteralPath $preflight) -or (Test-Path -LiteralPath $upgrade) -or
    (Test-Path -LiteralPath (Join-Path $own 'runs\tests_live_r5_continuation_20261020_a.xml'))) {
    throw 'Planned append-only destination already exists.'
}
$null = New-Item -ItemType Directory -Path $operational
try {
    Write-Receipt 'coordinator_started' @{ coordinator_windows_pid = $PID; baseline_windows_pid = $baselinePid;
        baseline_run = $baseline; stage_order = @($stages.name); source_pins = @(Get-PinChecks) }
    while (Get-Process -Id $baselinePid -ErrorAction SilentlyContinue) { Start-Sleep -Seconds $PollSeconds }
    Write-Receipt 'baseline_process_finished' @{ baseline_windows_pid = $baselinePid }
    Write-Receipt 'baseline_lock_verified' (Assert-BaselineLock)
    if ((Test-Path -LiteralPath (Join-Path $baseline 'evaluation')) -or
        (Test-Path -LiteralPath (Join-Path $baseline 'report_manifest.json'))) { throw 'Baseline evaluation already exists; stop instead of overwriting.' }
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
    Invoke-Stage ($stages | Where-Object { $_.name -eq 'evaluate_r5' })
    Write-Receipt 'r5_measured' (Assert-Summary $upgrade 'CAPABILITY_R5_DEV_MEASURED_NOT_PRODUCTION_ACCEPTED' 12)
    Invoke-Stage ($stages | Where-Object { $_.name -eq 'pytest_v11' })
    Write-Receipt 'continuation_complete' @{ status = 'R5_CONTINUATION_MEASURED_TESTED_NOT_PRODUCTION_ACCEPTED';
        baseline_run = $baseline; r5_run = $upgrade; test_xml = $xml; service_promoted = $false }
} catch {
    Write-Receipt 'continuation_stopped' @{ status = 'STOPPED_NO_AUTOMATIC_REPAIR'; error_type = $_.Exception.GetType().FullName;
        operational_error = $_.Exception.Message; service_promoted = $false }
    throw
}
