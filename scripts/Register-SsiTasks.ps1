# New, isolated schedules only. Existing schedules retain their triggers and arguments.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Venv,
    [Parameter(Mandatory)][string]$Config,
    [Parameter(Mandatory)][ValidatePattern('^[a-zA-Z0-9_-]+$')][string]$Prefix,
    [switch]$Apply
)
$ErrorActionPreference='Stop'
$root = (Resolve-Path "$PSScriptRoot\..\backend\scripts\market_parquet").Path
$configPath=(Resolve-Path -LiteralPath $Config).Path
$exe=(Resolve-Path -LiteralPath (Join-Path $Venv 'Scripts\pythonw.exe')).Path
if (-not (Test-Path -LiteralPath (Join-Path $Venv 'pyvenv.cfg'))) {throw 'Expected virtual environment'}
if ((Get-TimeZone).BaseUtcOffset.TotalHours -ne 7) {throw 'Schedule requires UTC+7'}
$tasks=@(
    @{Name="$Prefix-Parquet";File='universe.py';Minute=15;Repeat=30}
    @{Name="$Prefix-Import";File='consume.py';Minute=16;Repeat=5}
)
$all=Get-ScheduledTask
foreach ($t in $tasks) {
    $path=(Resolve-Path -LiteralPath (Join-Path $root $t.File)).Path
    $t.Arguments='-B -X utf8 "'+$path+'" "'+$configPath+'"'
    $current=@($all | Where-Object { $_.TaskName -eq $t.Name })
    $others=@($all | Where-Object { $_.TaskName -ne $t.Name -and
        ($_.Actions.Arguments -like ('*'+$path+'*') -or ($_.Actions.Arguments -like ('*'+$configPath+'*') -and $_.Actions.Arguments -like ('*'+$t.File+'*'))) })
    if ($others.Count) {throw 'Duplicate entry point or config'}
    if ($current.Count -gt 1 -or ($current.Count -eq 1 -and
        ($current[0].TaskPath -ne '\' -or $current[0].Actions.Count -ne 1 -or
        $current[0].Actions[0].Arguments -cne $t.Arguments -or $current[0].Actions[0].Execute -ne $exe))) {
        throw 'Different task exists. Inspect or use Set-SsiWindowless.ps1.'
    }
    $t.New=($current.Count -eq 0)
    [pscustomobject]@{Task=$t.Name;Change=$t.New;Interpreter='pythonw.exe'}
}
if (-not $Apply) {return}
$principal=New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
$settings=New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2)
$created=@()
try {
    foreach ($t in $tasks) {
        if (-not $t.New) {continue}
        $action=New-ScheduledTaskAction -Execute $exe -Argument $t.Arguments -WorkingDirectory $root
        # One repeating trigger includes 08:15/18:15 or 08:16/18:16.
        $start=(Get-Date).Date.AddMinutes($t.Minute)
        while ($start -le (Get-Date)) {$start=$start.AddMinutes($t.Repeat)}
        $trigger=New-ScheduledTaskTrigger -Once -At $start -RepetitionInterval (New-TimeSpan -Minutes $t.Repeat)
        Register-ScheduledTask -Action $action -Trigger $trigger -Principal $principal -Settings $settings -TaskName $t.Name -TaskPath '\' | Out-Null
        $created+=$t.Name
    }
} catch {
    foreach ($name in $created) {Unregister-ScheduledTask -TaskPath '\' -TaskName $name -Confirm:$false}
    throw
}
