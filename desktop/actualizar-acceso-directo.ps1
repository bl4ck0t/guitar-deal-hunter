# Actualiza los accesos directos de Windows (Escritorio, Menu Inicio y Barra de tareas)
# para que apunten a la ubicacion actual de "app\Guitar Hub\Guitar Hub.exe".
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$exe  = Join-Path $root 'app\Guitar Hub\Guitar Hub.exe'
$icon = Join-Path $PSScriptRoot 'icon.ico'

if (-not (Test-Path -LiteralPath $exe)) {
    throw "No encontre $exe. Ejecuta primero .\desktop\build.ps1"
}

$ws = New-Object -ComObject WScript.Shell

function Set-HubShortcut([string]$lnkPath) {
    $dir = Split-Path -Parent $lnkPath
    if (-not (Test-Path -LiteralPath $dir)) { return }
    $sc = $ws.CreateShortcut($lnkPath)
    $sc.TargetPath = $exe
    $sc.WorkingDirectory = Split-Path -Parent $exe
    if (Test-Path -LiteralPath $icon) { $sc.IconLocation = "$icon,0" }
    $sc.Description = 'Guitar Hub — Radar de guitarras usadas'
    $sc.Save()
    Write-Host "Actualizado: $lnkPath -> $exe" -ForegroundColor Green
}

# 1. Escritorio (detecta automaticamente Escritorio real, incluso en OneDrive)
$desktop = [Environment]::GetFolderPath('Desktop')
Set-HubShortcut (Join-Path $desktop 'Guitar Hub.lnk')

# 2. Menu Inicio (Programas)
$startMenu = [Environment]::GetFolderPath('Programs')
Set-HubShortcut (Join-Path $startMenu 'Guitar Hub.lnk')

# 3. Cualquier otro acceso directo existente en Barra de tareas / Inicio / Escritorio local que apunte a Guitar Hub.exe
$extraDirs = @(
    (Join-Path $env:APPDATA 'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar'),
    (Join-Path $env:USERPROFILE 'Desktop'),
    (Join-Path $env:USERPROFILE 'Escritorio')
) | Select-Object -Unique

foreach ($d in $extraDirs) {
    if (-not (Test-Path -LiteralPath $d)) { continue }
    Get-ChildItem -LiteralPath $d -Filter '*.lnk' -ErrorAction SilentlyContinue | ForEach-Object {
        try {
            $sc = $ws.CreateShortcut($_.FullName)
            if ($sc.TargetPath -like '*Guitar Hub.exe*') {
                Set-HubShortcut $_.FullName
            }
        } catch {}
    }
}
