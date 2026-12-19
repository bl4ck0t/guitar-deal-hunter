$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$pythonPath = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Falta .venv. Sigue el README.' }
$npmPath = (Get-Command npm.cmd -ErrorAction Stop).Source
$frontendRoot = Join-Path $projectRoot 'frontend'
Write-Host 'Iniciando Deal Radar en http://localhost:5173' -ForegroundColor Green
Write-Host 'El radar no requiere Ollama.'
$backendProcess = Start-Process -FilePath $pythonPath -ArgumentList '-m', 'uvicorn', 'backend.app.main:app', '--host', '127.0.0.1', '--port', '8000' -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $projectRoot 'backend.log') -RedirectStandardError (Join-Path $projectRoot 'backend-error.log') -PassThru
$frontendProcess = Start-Process -FilePath $npmPath -ArgumentList 'run', 'dev', '--', '--host', '127.0.0.1' -WorkingDirectory $frontendRoot -WindowStyle Hidden -RedirectStandardOutput (Join-Path $projectRoot 'frontend.log') -RedirectStandardError (Join-Path $projectRoot 'frontend-error.log') -PassThru
Write-Host "Procesos: backend $($backendProcess.Id), frontend $($frontendProcess.Id). Registros: backend-error.log / frontend-error.log."
Write-Host 'Abre http://localhost:5173. Para detener los servicios cierra sus procesos desde el Administrador de tareas.'

