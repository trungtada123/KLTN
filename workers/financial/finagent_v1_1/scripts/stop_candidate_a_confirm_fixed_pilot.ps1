param(
    [switch]$DryRun,
    [switch]$Legacy,
    [ValidateRange(0, 60)]
    [int]$WaitSeconds = 30
)

$ErrorActionPreference = 'Stop'
$PilotStopRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
if ($PilotStopRoot -ne 'D:\experiments\finagent_v1_1') {
    throw 'Stop helper must remain in the registered D:\experiments\finagent_v1_1 workspace.'
}
$PilotStopArguments = @('-d', 'FinAgentFinalV1', '--exec',
    '/mnt/d/experiments/finagent_v1_1/.venv/bin/python', '-B',
    '/mnt/d/experiments/finagent_v1_1/scripts/stop_candidate_a_confirm_fixed_pilot_v1.py',
    '--wait-seconds', [string]$WaitSeconds)
if (-not $DryRun) {
    $PilotStopArguments += '--stop'
}
if ($Legacy) { $PilotStopArguments += '--legacy' }
& wsl.exe @PilotStopArguments
$PilotStopExit = $LASTEXITCODE
if ($PilotStopExit -eq 2) {
    Write-Warning 'Graceful stop was requested. The exact pilot process is still finishing work; wait and inspect with -DryRun before restarting.'
} elseif ($PilotStopExit -ne 0) {
    Write-Warning 'Stop helper failed. No fallback process or WSL-wide shutdown was attempted.'
}
exit $PilotStopExit
