# Windows PowerShell 5.1+ / PowerShell 7. Preview by default.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$MarketDir,
    [Parameter(Mandatory)][string]$ImportTask,
    [Parameter(Mandatory)][string]$DownloadTask,
    [string]$TaskPath = '\',
    [switch]$Apply
)
$ErrorActionPreference = 'Stop'
if ($ImportTask -eq $DownloadTask -or ($ImportTask+$DownloadTask+$TaskPath) -match '[*?\[\]]') {
    throw 'Specify two distinct, literal task names and a literal task folder.'
}
$root = (Resolve-Path -LiteralPath $MarketDir).Path
if (-not (Select-String -LiteralPath (Join-Path $root 'ingest.py') -SimpleMatch 'CREATE_NO_WINDOW' -Quiet)) {
    throw 'Check the Docker subprocess flags in ingest.py first.'
}
$plans = foreach ($name in @($ImportTask,$DownloadTask)) {
    $task = Get-ScheduledTask -TaskName $name -TaskPath $TaskPath
    if ($task.State -ne 'Ready' -or @($task.Actions).Count -ne 1) { throw "Not ready or multiple actions: $name" }
    $a = $task.Actions[0]
    $script = if ($name -eq $ImportTask) { 'consume.py' } else { 'universe.py' }
    $file = (Resolve-Path -LiteralPath (Join-Path $root $script)).Path
    $pattern = '^\s*(?:(?:-B|-X\s+utf8)\s+)*(?:"'+[regex]::Escape($file)+'"|'+[regex]::Escape($file)+')(?=\s|$)'
    if ($a.Arguments -notmatch $pattern -or (Split-Path $a.Execute -Leaf) -notin @('python.exe','pythonw.exe')) {
        throw "Unexpected interpreter or entry point: $name"
    }
    $exe = (Resolve-Path -LiteralPath (Join-Path (Split-Path $a.Execute -Parent) 'pythonw.exe')).Path
    if (-not (Test-Path -LiteralPath (Join-Path (Split-Path (Split-Path $exe -Parent) -Parent) 'pyvenv.cfg'))) { throw 'Expected venv' }
    $xml = Export-ScheduledTask -TaskPath $TaskPath -TaskName $name
    [pscustomobject]@{Name=$name;Exe=$exe;Old=$a;Xml=$xml;Change=($exe -ne $a.Execute)}
}
$plans | Select-Object Name,Change,@{Name='Target';Expression={Split-Path $_.Exe -Leaf}}
if (-not $Apply -or -not ($plans | Where-Object Change)) { return }
$backup = Join-Path $env:LOCALAPPDATA ('AstroFi\SSI-task-backups\'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $backup -Force | Out-Null
Write-Output "Private backup: $backup"
foreach ($p in $plans) {
    $p.Xml | Set-Content -LiteralPath (Join-Path $backup ($p.Name+'.xml')) -Encoding Unicode
}
$changed = @()
try {
    foreach ($p in $plans) {
        if (-not $p.Change) { continue }
        $n = $p.Name
        if ((Export-ScheduledTask -TaskPath $TaskPath -TaskName $n) -cne $p.Xml) { throw "Task changed: $n" }
        $opts = @{Execute=$p.Exe;Argument=$p.Old.Arguments}
        if ($p.Old.WorkingDirectory) { $opts.WorkingDirectory=$p.Old.WorkingDirectory }
        if ($p.Old.Id) { $opts.Id=$p.Old.Id }
        $action = New-ScheduledTaskAction @opts
        Set-ScheduledTask -TaskName $n -TaskPath $TaskPath -Action $action | Out-Null
        $changed += $p
        $before = ([xml]$p.Xml).Task
        $after = ([xml](Export-ScheduledTask -TaskName $n -TaskPath $TaskPath)).Task
        if ($after.Actions.Exec.Command -ne $p.Exe -or
            $before.Actions.Exec.Arguments -cne $after.Actions.Exec.Arguments -or
            $before.Actions.Exec.WorkingDirectory -cne $after.Actions.Exec.WorkingDirectory -or
            $before.Triggers.OuterXml -cne $after.Triggers.OuterXml -or
            $before.Settings.OuterXml -cne $after.Settings.OuterXml -or
            $before.Principals.OuterXml -cne $after.Principals.OuterXml) { throw "Verify task configuration: $n" }
    }
} catch {
    foreach ($p in $changed) {
        Set-ScheduledTask -TaskName $p.Name -TaskPath $TaskPath -Action $p.Old -ErrorAction Continue | Out-Null
    }
    throw
}
