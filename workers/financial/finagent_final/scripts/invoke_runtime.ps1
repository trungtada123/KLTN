param([Parameter(Mandatory=$true)][string[]]$FinagentArgs)
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Backend = Get-Content -LiteralPath (Join-Path $Root 'configs\runtime_backend.json') -Raw | ConvertFrom-Json
$env:PYTHONDONTWRITEBYTECODE = '1'
if ($Backend.backend -eq 'wsl') {
    $Python = $Backend.linux_project_root + '/.venv/bin/python'
    & wsl.exe -d $Backend.distribution --exec $Python -B -X utf8 ($Backend.linux_project_root + '/scripts/run_stage_supervised.py') @FinagentArgs
} else {
    & (Join-Path $Root '.venv\Scripts\python.exe') -B -X utf8 -m finagent @FinagentArgs
}
if ($LASTEXITCODE -ne 0) { throw ('FinAgent stage fail, exit=' + $LASTEXITCODE + '; giữ attempt và không đổi frozen parameters.') }
