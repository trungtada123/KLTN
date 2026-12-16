[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot 'continue_live_r5_20261020.ps1'
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw 'Coordinator script is missing.'
}
$tokens = $null
$parseErrors = $null
[System.Management.Automation.Language.Parser]::ParseFile($scriptPath, [ref]$tokens, [ref]$parseErrors) | Out-Null
if ($parseErrors.Count -ne 0) {
    throw ('Coordinator syntax errors: ' + ($parseErrors.Message -join '; '))
}
$planText = & $scriptPath -PlanOnly
$plan = ($planText -join [Environment]::NewLine) | ConvertFrom-Json
$expectedOrder = @('wait_baseline', 'verify_baseline_lock', 'evaluate_baseline',
    'r5_preflight', 'r5_predict', 'evaluate_r5', 'pytest_v11')
if (($plan.stages.name -join ',') -ne ($expectedOrder -join ',')) {
    throw 'Unexpected stage order.'
}
if ($plan.classification -ne 'PLAN_ONLY_NO_INFERENCE_NETWORK_OR_GOLD') {
    throw 'Plan-only classification changed.'
}
if ($plan.baseline_windows_pid -ne 14520 -or $plan.baseline_run -notlike '*live_baseline_r5_20261020_b') {
    throw 'Baseline wait target changed.'
}
if ($plan.source_pins.Count -ne 3 -or @($plan.source_pins | Where-Object { -not $_.passed }).Count -ne 0) {
    throw 'Literal runner/evaluator/config pin verification failed.'
}
if ($planText -match 'qa_gold|questions_inference|GEMINI_API_KEY|LANDINGAI_API_KEY|\.env') {
    throw 'Plan includes forbidden content or secret paths.'
}
foreach ($stage in $plan.stages) {
    if ($stage.name -in @('evaluate_baseline', 'r5_preflight', 'r5_predict', 'evaluate_r5', 'pytest_v11')) {
        if ($stage.executable -ne 'wsl.exe' -or $stage.arguments[0] -ne '-d' -or $stage.arguments[1] -ne 'FinAgentFinalV1') {
            throw 'Unexpected process boundary.'
        }
        if ($stage.arguments -contains '--require-escalated' -or $stage.arguments -contains '-c') {
            throw 'Shell command injection boundary changed.'
        }
    }
}
if (($plan.stages | Where-Object { $_.name -eq 'pytest_v11' }).arguments -notcontains 'pytest') {
    throw 'Full suite command is missing.'
}
if (($plan.stages | Where-Object { $_.name -eq 'r5_predict' }).arguments -notcontains '--baseline') {
    throw 'R5 predictor must explicitly reference the locked fresh baseline.'
}
[pscustomobject]@{
    status = 'PASS_COORDINATOR_SYNTAX_AND_PLAN_ONLY'
    checks = 10
    processes_started = 0
    inference_executed = $false
    network_calls = 0
    gold_content_reads = 0
    stage_order = $expectedOrder
} | ConvertTo-Json -Depth 8
