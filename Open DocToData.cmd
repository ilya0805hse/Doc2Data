@echo off
setlocal
title DocToData
pushd "%~dp0" || goto failure

if exist ".venv-windows\Scripts\python.exe" goto launch

py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 (
    py -3 -m venv ".venv-windows"
    if errorlevel 1 goto failure
    goto launch
)

python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 (
    echo Install Python 3.10 or newer from python.org, then open this launcher again.
    goto failure
)
python -m venv ".venv-windows"
if errorlevel 1 goto failure

:launch
".venv-windows\Scripts\python.exe" -X utf8 -m scripts.launch %*
if errorlevel 1 goto failure
exit /b 0

:failure
echo.
echo DocToData could not start. Review the message above.
pause
exit /b 1
