$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'setup_env.ps1')
& (Join-Path $PSScriptRoot 'run_dev_regression.ps1')
& (Join-Path $PSScriptRoot 'invoke_runtime.ps1') -FinagentArgs @('verbalize','--dataset','dev')
& (Join-Path $PSScriptRoot 'invoke_runtime.ps1') -FinagentArgs @('evaluate','--dataset','dev')
& (Join-Path $PSScriptRoot 'run_acb_pipeline.ps1')
& (Join-Path $PSScriptRoot 'run_evaluation.ps1')
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Backend = Get-Content -LiteralPath (Join-Path $Root 'configs\runtime_backend.json') -Raw | ConvertFrom-Json
& wsl.exe -d $Backend.distribution --exec ($Backend.linux_project_root + '/.venv/bin/python') -B -X utf8 ($Backend.linux_project_root + '/scripts/summarize_status.py')
