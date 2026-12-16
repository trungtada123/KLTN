[CmdletBinding(SupportsShouldProcess)]
param()
$ErrorActionPreference = 'Stop'
$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Distro = 'FinAgentFinalV1'
$Names = (& wsl.exe --list --quiet) -replace "`0", ''
if ($Names -contains $Distro) {
    $Registration = Get-ChildItem 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss' | ForEach-Object { Get-ItemProperty $_.PSPath } | Where-Object { $_.DistributionName -eq $Distro }
    $BasePath = if ($Registration) { $Registration.BasePath -replace '^\\\\\?\\', '' } else { '' }
    $Expected = [IO.Path]::GetFullPath((Join-Path $Root '.runtime_cache\wsl_distro'))
    if (-not $Registration -or [IO.Path]::GetFullPath($BasePath.TrimEnd('\')) -ne $Expected) { throw 'Do not unregister an unowned distro.' }
    if ($PSCmdlet.ShouldProcess($Expected, 'Xóa duy nhất isolated WSL runtime FinAgentFinalV1')) {
        & wsl.exe --terminate $Distro
        & wsl.exe --unregister $Distro
        if ($LASTEXITCODE -ne 0) { throw 'Owned runtime unregister failed; do not delete active VHD.' }
    }
}
foreach ($Name in @('.venv', '.runtime_cache')) {
    $Target = [IO.Path]::GetFullPath((Join-Path $Root $Name))
    if ((Split-Path -Parent $Target) -ne $Root -or (Split-Path -Leaf $Target) -ne $Name) {
        throw 'Unsafe cleanup path.'
    }
    if (Test-Path -LiteralPath $Target) {
        $Item = Get-Item -LiteralPath $Target -Force
        if ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Không recursive-delete symlink/junction.' }
        if ($PSCmdlet.ShouldProcess($Target, 'Xóa isolated runtime/cache, giữ source/results')) {
            Remove-Item -LiteralPath $Target -Recurse -Force
        }
    }
}
