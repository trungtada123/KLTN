$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$required = @(
  "backend/app/main.py",
  "backend/app/api/v1/router.py",
  "backend/app/contexts/market/domain",
  "backend/app/contexts/financial/application",
  "backend/app/contexts/portfolio/domain",
  "backend/app/contexts/backtesting/application",
  "frontend/src/app",
  "frontend/src/api",
  "contracts/json-schema",
  "data/manifests",
  "docs/planning/ke_hoach_hien_thuc_hoa_finagent.md",
  "infra/compose/docker-compose.core.yml"
)

foreach ($path in $required) {
  if (-not (Test-Path (Join-Path $root $path))) {
    throw "Missing required path: $path"
  }
}

$forbidden = @("_source_dataplatforms", "_tmp_bao", "tmp_bao_cao_render", "_qa_bao_cao")
foreach ($path in $forbidden) {
  $candidate = Join-Path $root $path
  if (Test-Path $candidate) {
    Write-Host "Ignored local reference/temp path present: $path"
  }
}

$contextRoots = Get-ChildItem (Join-Path $root "backend/app/contexts") -Directory | Where-Object { $_.Name -ne "shared" }
foreach ($context in $contextRoots) {
  foreach ($layer in @("domain", "application", "infrastructure")) {
    if (-not (Test-Path (Join-Path $context.FullName $layer))) {
      throw "Context $($context.Name) is missing layer $layer"
    }
  }
}

Write-Host "FinAgent structure check passed."
