# Launch the Infoflow local GUI using the project venv (.venv-codex).
# Launching with this interpreter is important: the GUI spawns each pipeline
# stage with the SAME Python (sys.executable), so the venv's infoflow deps are
# used for the actual runs.
# Usage:  ./run_gui.ps1
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here
$py = Join-Path $here ".venv-codex/Scripts/python.exe"
if (-not (Test-Path $py)) { $py = "python" }   # fallback if the venv is absent
& $py -m streamlit run (Join-Path $here "gui/app.py")
