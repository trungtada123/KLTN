$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'continue_outcomes_r5_20261021.ps1'
$zero = '0' * 64
$plan = & $script -OutcomeRunnerSha256 $zero -ReferenceAdapterSha256 $zero -PlanOnly | ConvertFrom-Json
if ($plan.processes_started -ne 0 -or $plan.all_pins_match -ne $false -or
    ($plan.stages.name -join ',') -cne 'baseline_outcomes,evaluate_baseline,r5_preflight,r5_predict,evaluate_r5,pytest_v11') {
    throw 'PlanOnly must expose fixed order without authorizing an unreviewed hash.'
}
if ($plan.stages[0].arguments -notcontains '--failed-resume-attempt' -or
    $plan.stages[3].arguments -notcontains 'predict' -or
    $plan.stages[4].arguments -notcontains 'evaluate') { throw 'Incorrect fixed stage arguments.' }
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($script, [ref]$tokens, [ref]$errors)
if ($errors.Count -ne 0) { throw 'PowerShell parse error.' }
$fn = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
    $node.Name -eq 'Invoke-CheckedNative' }, $true)
Invoke-Expression $fn.Extent.Text
$fixture = Join-Path ([System.IO.Path]::GetTempPath()) ('finagent_outcomes_' + [guid]::NewGuid().ToString('N'))
$null = New-Item -ItemType Directory -Path $fixture
$powerShell = (Get-Process -Id $PID).Path
$good = Invoke-CheckedNative $powerShell @('-NoProfile', '-Command', 'exit 0') (Join-Path $fixture 'ok.out') (Join-Path $fixture 'ok.err')
if ($good -cne 0) { throw 'Successful native process must report integer zero.' }
$bad = Invoke-CheckedNative $powerShell @('-NoProfile', '-Command', 'exit 7') (Join-Path $fixture 'bad.out') (Join-Path $fixture 'bad.err')
if ($bad -cne 7) { throw 'Failed native process must retain exit code 7, not null or zero.' }
$blocked = $false
try { $null = Invoke-CheckedNative $powerShell @('-NoProfile', '-Command', 'exit 0') (Join-Path $fixture 'ok.out') (Join-Path $fixture 'other.err') }
catch { $blocked = $true }
if (-not $blocked) { throw 'Existing logs must not be overwritten.' }
'PASS_OUTCOMES_COORDINATOR_TESTS fixed_plan=true native_exit_codes=0,7 append_only_logs=true'
