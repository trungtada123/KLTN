[CmdletBinding()]
param(
    [ValidateSet('build','verify')][string]$Action='build',
    [string]$DataDir="$HOME/AstroFi-Demo-Data",
    [string]$Zip="$HOME/Downloads/AstroFi-Data-v2.zip",
    [string]$Python
)
$ErrorActionPreference='Stop'
$repo=(Resolve-Path "$PSScriptRoot/../..").Path
$target=$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DataDir)
$builder="$repo/workers/financial/package_demo.py"
if ($Action -eq 'build') {
    if (Test-Path -LiteralPath $target) { throw 'Use a new destination. Keep existing data for rollback.' }
    $Zip=(Resolve-Path -LiteralPath $Zip).Path
} elseif (!(Test-Path -LiteralPath $target -PathType Container)) { throw 'Missing demo directory' }

if ($Python) {
    $params=@('-I','-B',$builder,$Action,$target)
    if ($Action -eq 'build') { $params+=@('--data',$Zip) }
    & $Python @params
    if ($LASTEXITCODE) { throw 'Financial package failed verification' }
    return
}
# Expose only the pinned sources and a fresh staging folder to the builder.
$options=@('run','--rm','--network','none','-v',"${repo}/workers/financial:/repo/workers/financial:ro",
    '-v',"${repo}/backend/scripts/financial_catalog_worker.py:/repo/backend/scripts/financial_catalog_worker.py:ro")
$command=@('python:3.12-slim','python','-I','-B','/repo/workers/financial/package_demo.py',$Action,'/out/demo')
if ($Action -eq 'build') {
    $staging=Join-Path (Split-Path $target) ('.financial-'+[guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $staging | Out-Null
    $options+=@('-v',"${staging}:/out",'-v',"${Zip}:/input.zip:ro")
    $command+=@('--data','/input.zip')
} else {
    $options+=@('-v',"${target}:/out/demo:ro")
}
docker @options @command
if ($LASTEXITCODE) { throw 'Financial packaging failed. Keep the previous release.' }
if ($Action -eq 'build') {
    [IO.Directory]::Move("$staging/demo",$target)
    [IO.Directory]::Delete($staging,$false)
}
