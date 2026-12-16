$ErrorActionPreference = 'Stop'
$TaskRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$TaskRun = [IO.Path]::GetFullPath((Join-Path $TaskRoot 'runs\dialogue_repair_20261103_a'))
$TaskArchive = [IO.Path]::GetFullPath((Join-Path $TaskRun 'attempts\gate_002'))
if (-not $TaskRun.StartsWith($TaskRoot + '\') -or -not $TaskArchive.StartsWith($TaskRun + '\')) { throw 'Archive target is outside intended workspace.' }
if (Test-Path -LiteralPath $TaskArchive) { throw 'Do not overwrite gate attempt.' }
$TaskGate = Get-Content -LiteralPath (Join-Path $TaskRun 'gate_review.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if ($TaskGate.gate -ne 'FAIL' -and -not ($TaskGate.status -eq 'FAIL_TARGETED_DIALOGUE_GATE' -and $TaskGate.deployment_gate_passed -eq $false)) { throw 'Only archive the completed failed gate.' }
$TaskReg = Get-Content -LiteralPath (Join-Path $TaskRun 'preregistration.json') -Raw -Encoding UTF8 | ConvertFrom-Json
New-Item -ItemType Directory -Path $TaskArchive | Out-Null
foreach ($TaskPin in $TaskReg.implementation_pins.PSObject.Properties) {
  $TaskSource = [IO.Path]::GetFullPath((Join-Path $TaskRoot $TaskPin.Name))
  $TaskDestination = [IO.Path]::GetFullPath((Join-Path (Join-Path $TaskArchive 'implementation_snapshot') $TaskPin.Name))
  if (-not $TaskSource.StartsWith($TaskRoot + '\') -or -not $TaskDestination.StartsWith($TaskArchive + '\')) { throw 'Snapshot path outside workspace.' }
  if ((Get-FileHash -LiteralPath $TaskSource -Algorithm SHA256).Hash.ToLowerInvariant() -ne $TaskPin.Value) { throw 'Source already drifted before snapshot.' }
  New-Item -ItemType Directory -Path (Split-Path -Parent $TaskDestination) -Force | Out-Null
  Copy-Item -LiteralPath $TaskSource -Destination $TaskDestination
}
foreach ($TaskName in @('preregistration.json','gate_http_trace.jsonl','gate_predictions_lock.json','gate_provider_state.json','gate_api_audit.jsonl','gate_review.json','gate_review.md','gate_journal','gate_provider','core_tests.xml','api_tests.xml','api_test_summary.json','core_test_summary.json','hpg_cached_proposal_replay.json','automated_tests.xml','third_turn_cached_replay.json')) {
  $TaskSource = [IO.Path]::GetFullPath((Join-Path $TaskRun $TaskName))
  $TaskDestination = [IO.Path]::GetFullPath((Join-Path $TaskArchive $TaskName))
  if (-not $TaskSource.StartsWith($TaskRun + '\') -or -not $TaskDestination.StartsWith($TaskArchive + '\')) { throw 'Move path outside exact run/attempt.' }
  if (Test-Path -LiteralPath $TaskSource) { Move-Item -LiteralPath $TaskSource -Destination $TaskDestination }
}
Write-Output 'FAILED_GATE_002_ARCHIVED_WITH_EXACT_IMPLEMENTATION'
