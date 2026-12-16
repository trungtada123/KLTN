param([Parameter(ValueFromRemainingArguments=$true)][string[]]$PipelineArgs)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Linux = '/mnt/' + $Root.Substring(0,1).ToLowerInvariant() + $Root.Substring(2).Replace('\','/')
& wsl.exe -d FinAgentFinalV1 --exec /usr/bin/env "PYTHONPATH=$Linux/src" "PYTHONPYCACHEPREFIX=$Linux/.runtime_cache/pycache" "$Linux/.venv/bin/python" -B -m finagent_v11 @PipelineArgs
if ($LASTEXITCODE -ne 0) { throw 'FinAgent v1.1 command failed; no release claimed.' }
