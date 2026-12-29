@echo off
pushd "%~dp0" || exit /b 1
if exist "OptiCue.exe" (
    start "" "%~dp0OptiCue.exe"
) else (
    start "" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0launcher.py"
)
popd
