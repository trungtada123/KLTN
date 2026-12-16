$ErrorActionPreference = 'Stop'
$Root = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$Listeners = @(Get-NetTCPConnection -LocalPort 8787 -State Listen -ErrorAction SilentlyContinue)
if ($Listeners.Count -gt 0) {
    throw 'Port 8787 is already in use; no process was stopped.'
}
$Cache = Join-Path $Root '.runtime_cache'
[IO.Directory]::CreateDirectory($Cache) | Out-Null
$Stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ')
$Stdout = Join-Path $Cache ("service_stdout_" + $Stamp + '.log')
$Stderr = Join-Path $Cache ("service_stderr_" + $Stamp + '.log')
$Arguments = @('-d', 'FinAgentFinalV1', '--exec', '/usr/bin/env',
    'PYTHONPATH=/mnt/d/experiments/finagent_v1_1/src',
    '/mnt/d/experiments/finagent_v1_1/.venv/bin/python', '-B', '-m', 'finagent_v11',
    'serve', '--config', '/mnt/d/experiments/finagent_v1_1/configs/service.local.json', '--local-demo')
$Process = Start-Process -FilePath 'wsl.exe' -ArgumentList $Arguments -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $Stdout -RedirectStandardError $Stderr
$Receipt = @{ windows_launcher_pid = $Process.Id; mode = 'LOCAL_SHADOW_DEMO';
    url = 'http://127.0.0.1:8787'; timestamp = $Stamp; stdout = $Stdout; stderr = $Stderr;
    production_release_approved = $false; public_network_exposed = $false }
[IO.File]::WriteAllText((Join-Path $Cache ('service_process_' + $Stamp + '.json')),
    ($Receipt | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
for ($Attempt = 0; $Attempt -lt 60; $Attempt++) {
    if ($Process.HasExited) {
        throw ('Shadow service failed; inspect ' + $Stderr)
    }
    try {
        $Health = Invoke-RestMethod -Uri 'http://127.0.0.1:8787/health' -TimeoutSec 2
        if ($Health.mode -eq 'SHADOW' -and -not $Health.production_verified) {
            Write-Output 'SHADOW_ONLY http://127.0.0.1:8787/'
            exit 0
        }
    } catch {
        Start-Sleep -Milliseconds 500
    }
}
throw ('Shadow service did not become healthy; inspect ' + $Stderr)
