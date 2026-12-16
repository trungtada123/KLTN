$ErrorActionPreference = 'Stop'
$Root = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$Cache = Join-Path $Root '.runtime_cache'
[IO.Directory]::CreateDirectory($Cache) | Out-Null
$Stamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssfffZ')
$Stdout = Join-Path $Cache ('hpg_parser_stdout_' + $Stamp + '.log')
$Stderr = Join-Path $Cache ('hpg_parser_stderr_' + $Stamp + '.log')
$Arguments = @('-d', 'FinAgentFinalV1', '--exec',
    '/mnt/d/experiments/finagent_v1_1/.parser_venv/bin/python', '-B',
    '/mnt/d/experiments/finagent_v1_1/scripts/intake_hpg_development.py',
    '--project-root', '/mnt/d/experiments', '--run-parser')
$Process = Start-Process -FilePath 'wsl.exe' -ArgumentList $Arguments -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $Stdout -RedirectStandardError $Stderr
$Receipt = @{ timestamp = $Stamp; windows_launcher_pid = $Process.Id;
    phase = 'V11_HPG_DEVELOPMENT_SOURCE_INTAKE'; parser_requests_maximum = 1;
    sdk_version = '1.18.1'; model_fallback = $false; stdout = $Stdout; stderr = $Stderr;
    gold_authoring = $false; retrieval = $false; inference = $false; fpt_content_reads = 0 }
$ReceiptPath = Join-Path $Cache ('hpg_parser_process_' + $Stamp + '.json')
[IO.File]::WriteAllText($ReceiptPath, ($Receipt | ConvertTo-Json), [Text.UTF8Encoding]::new($false))
Write-Output ('HPG parser job started. Receipt: ' + $ReceiptPath)
