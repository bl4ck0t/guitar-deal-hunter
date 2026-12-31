# Compila "app\Guitar Hub\Guitar Hub.exe". Cierra la app antes de ejecutarlo.
param([string]$Dist)  # otra carpeta de salida, p. ej. para probar con la app abierta
$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot
if (-not $Dist) { $Dist = Join-Path $root 'app' }
$py = Join-Path $root '.venv\Scripts\python.exe'
& $py -m pip install -q --disable-pip-version-check -r (Join-Path $root 'hub\requirements.txt') pyinstaller
if ($LASTEXITCODE -ne 0) { throw 'No se pudieron instalar las dependencias.' }
# Marco de la ventana: C# con el compilador que ya trae Windows.
$native = Join-Path $root 'hub\native'
New-Item -ItemType Directory -Force $native | Out-Null
$gac = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319"
& "$gac\csc.exe" /nologo /target:library /optimize+ /platform:x64 "/out:$native\WindowFrame.dll" `
    /reference:System.Windows.Forms.dll /reference:System.Drawing.dll (Join-Path $PSScriptRoot 'WindowFrame.cs')
if ($LASTEXITCODE -ne 0) { throw 'No se pudo compilar el marco de la ventana.' }
# Algunos Python (p. ej. el de Codex) traen un ssl.py que lee este archivo: sin el, la app no puede usar HTTPS.
$extra = @()
$pem = & $py -c "import os, ssl; print(os.path.join(os.path.dirname(ssl.__file__), 'codex-rejected-cas.pem'))"
if (Test-Path -LiteralPath $pem) { $extra = @('--add-data', "$pem;.") }
& $py -m PyInstaller @extra --noconfirm --clean --windowed --name 'Guitar Hub' `
    --icon (Join-Path $PSScriptRoot 'icon.ico') `
    --paths $root `
    --add-data "$(Join-Path $root 'hub\static');hub\static" `
    --add-data "$native;hub\native" `
    --add-data "$(Join-Path $root 'hub\skills');hub\skills" `
    --collect-submodules uvicorn `
    --hidden-import duckduckgo_search `
    --hidden-import bs4 `
    --exclude-module tkinter `
    --distpath $Dist `
    --workpath (Join-Path $env:TEMP 'guitar-hub-build') `
    --specpath (Join-Path $env:TEMP 'guitar-hub-build') `
    (Join-Path $PSScriptRoot 'main.py')
if ($LASTEXITCODE -ne 0) { throw 'La compilacion fallo.' }
Write-Host "Listo: $(Join-Path $Dist 'Guitar Hub\Guitar Hub.exe')" -ForegroundColor Green
$scScript = Join-Path $PSScriptRoot 'actualizar-acceso-directo.ps1'
if ($Dist -eq (Join-Path $root 'app') -and (Test-Path -LiteralPath $scScript)) {
    & $scScript
}
