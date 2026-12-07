# Configura el entorno virtual e instala dependencias.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (Get-Command py -ErrorAction SilentlyContinue) {
    $python = "py"
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $python = "python"
} else {
    throw "No se encontró Python. Instala Python 3.11 o superior."
}

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creando entorno virtual .venv…"
    & $python -m venv .venv
}

Write-Host "Instalando dependencias…"
& ".\.venv\Scripts\python.exe" -m pip install --upgrade pip
& ".\.venv\Scripts\python.exe" -m pip install -r requirements.txt

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Se creó .env desde .env.example. Edita ROUTER_PASSWORD y DASHBOARD_PIN."
} else {
    Write-Host ".env ya existe; no se sobrescribió."
}

Write-Host ""
Write-Host "Listo. Ejecuta .\start.bat para iniciar el dashboard y el scheduler."
