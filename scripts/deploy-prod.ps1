<#
.SYNOPSIS
  Flujo serio de pase a producción: corre tests locales -> sube `main` -> promueve a `prod` -> dispara auto-deploy en Render + PWA.
.EXAMPLE
  .\scripts\deploy-prod.ps1
  .\scripts\deploy-prod.ps1 -Message "mejora filtro de gangas"
#>
param(
    [string]$Message = "",
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

Write-Host "==> 1/5 Verificando rama y cambios locales..." -ForegroundColor Cyan
$branch = (git rev-parse --abbrev-ref HEAD).Trim()
if ($branch -ne "main") {
    throw "Debes estar en la rama 'main' para promover a 'prod' (actual: $branch)."
}

$dirty = git status --porcelain
if ($dirty) {
    if (-not $Message) {
        throw "Tienes cambios sin commitear. Haz `git commit` primero o pásame -Message 'tu mensaje'."
    }
    git add -A
    git commit -m $Message
    if ($LASTEXITCODE -ne 0) { throw "Falló git commit." }
}

if (-not $SkipTests) {
    Write-Host "==> 2/5 Corriendo tests unitarios..." -ForegroundColor Cyan
    & $py -m unittest discover -s tests -p "test_hub_*.py" -v
    if ($LASTEXITCODE -ne 0) { throw "Los tests fallaron. Pase a prod cancelado." }
}

Write-Host "==> 3/5 Subiendo rama 'main' a GitHub..." -ForegroundColor Cyan
git push origin main
if ($LASTEXITCODE -ne 0) { throw "Falló git push origin main." }

Write-Host "==> 4/5 Promoviendo 'main' -> 'prod' (fast-forward / merge)..." -ForegroundColor Cyan
git fetch origin prod 2>$null
$hasProd = git show-ref --verify --quiet refs/heads/prod
if ($LASTEXITCODE -eq 0) {
    git checkout prod
} else {
    git checkout -b prod
}
git merge --ff-only main
if ($LASTEXITCODE -ne 0) {
    git merge --no-edit main
    if ($LASTEXITCODE -ne 0) {
        git checkout main
        throw "No se pudo mezclar main en prod automáticamente."
    }
}

Write-Host "==> 5/5 Publicando 'prod' (Render + PWA se actualizarán automáticamente)..." -ForegroundColor Cyan
git push -u origin prod
$pushRc = $LASTEXITCODE
git checkout main
if ($pushRc -ne 0) { throw "Falló git push origin prod." }

Write-Host "`nListo! GitHub Actions verificará el build y Render desplegará la nueva versión a tu celular en ~1-2 min." -ForegroundColor Green
