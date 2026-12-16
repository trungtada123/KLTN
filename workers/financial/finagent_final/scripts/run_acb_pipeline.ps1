$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$env:PYTHONDONTWRITEBYTECODE = '1'
& (Join-Path $PSScriptRoot 'invoke_runtime.ps1') -FinagentArgs @('acb-predict')
& (Join-Path $PSScriptRoot 'invoke_runtime.ps1') -FinagentArgs @('verbalize','--dataset','acb')
