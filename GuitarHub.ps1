# Inicia Guitar Hub (http://127.0.0.1:8765) y abre el navegador.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$py = Join-Path $root '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $py)) {
    Write-Host 'Creando entorno virtual (.venv)...' -ForegroundColor Yellow
    py -m venv (Join-Path $root '.venv')
}
& $py -c "import bs4, fastapi, playwright" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Instalando dependencias...' -ForegroundColor Yellow
    & $py -m pip install -q -r (Join-Path $root 'hub\requirements.txt')
    & $py -m playwright install chromium
}

$env:PYTHONIOENCODING = 'utf-8'
Set-Location $root
Write-Host 'Guitar Hub en http://127.0.0.1:8765  (Ctrl+C para detener)' -ForegroundColor Green
& $py -m hub
