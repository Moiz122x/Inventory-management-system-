$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$pythonExe = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $pythonExe)) {
  $launcher = Get-Command py -ErrorAction SilentlyContinue
  if ($launcher) {
    py -3 -m venv .venv
  } else {
    python -m venv .venv
  }
  $pythonExe = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
}

& $pythonExe -m pip install -r requirements.txt
& $pythonExe app.py
