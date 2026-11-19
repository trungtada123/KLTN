[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\financial-r2\Common.ps1')
$taskContext = Get-MainR2Context
$taskOutput = Join-Path $taskContext.Repo 'artifacts\qa\portable-check'
New-Item -ItemType Directory -Force -Path $taskOutput | Out-Null
& wsl.exe -d $taskContext.Distro -u root --cd "$($taskContext.LinuxRepo)/backend" --exec $taskContext.Python "$($taskContext.LinuxRepo)/scripts/qa/run_offline.py" --backend-only --output artifacts/qa/portable-check/backend
if ($LASTEXITCODE -ne 0) { throw 'Offline backend checks failed; see artifacts/qa/portable-check/backend.' }
& wsl.exe -d $taskContext.Distro -u root --cd "$($taskContext.LinuxRepo)/backend" --exec $taskContext.Python "$($taskContext.LinuxRepo)/scripts/qa/verify_market_etl_postgres.py"
if ($LASTEXITCODE -ne 0) { throw 'Isolated PostgreSQL checks failed; see artifacts/qa/market-etl-postgres.' }
& wsl.exe -d $taskContext.Distro -u root --cd "$($taskContext.LinuxRepo)/backend" --exec $taskContext.Python "$($taskContext.LinuxRepo)/scripts/qa/verify_chat_market_postgres.py"
if ($LASTEXITCODE -ne 0) { throw 'Chat Market PostgreSQL checks failed; see artifacts/qa/chat-market-postgres.' }
$taskPnpm = (Get-Command pnpm.cmd -ErrorAction Stop).Source
$taskSummary = @{backend='passed';postgres='passed';chat_postgres='passed'}
Push-Location $taskContext.Repo
try {
    foreach ($taskCheck in @('test','build')) {
        $taskPreviousPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & $taskPnpm --dir frontend $taskCheck 2>&1 | Out-File -LiteralPath (Join-Path $taskOutput "$taskCheck.log") -Encoding utf8
            $taskCode = $LASTEXITCODE
        } finally { $ErrorActionPreference = $taskPreviousPreference }
        if ($taskCode -ne 0) { throw "Frontend $taskCheck failed; see artifacts/qa/portable-check/$taskCheck.log." }
        $taskSummary[$taskCheck] = 'passed'
    }
    foreach ($taskCheck in @('test','build')) {
        $taskPreviousPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & $taskPnpm --dir admin-frontend $taskCheck 2>&1 | Out-File -LiteralPath (Join-Path $taskOutput "admin-$taskCheck.log") -Encoding utf8
            $taskCode = $LASTEXITCODE
        } finally { $ErrorActionPreference = $taskPreviousPreference }
        if ($taskCode -ne 0) { throw "Admin frontend $taskCheck failed; see artifacts/qa/portable-check/admin-$taskCheck.log." }
        $taskSummary["admin_$taskCheck"] = 'passed'
    }
} finally { Pop-Location }
$taskSummary | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $taskOutput 'summary.json') -Encoding UTF8
Write-Host 'Backend, isolated PostgreSQL, frontend tests and production build passed.'
Write-Host 'Browser verification is separate; see scripts/qa/README.md.'
