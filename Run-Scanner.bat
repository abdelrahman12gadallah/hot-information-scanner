@echo off
setlocal DisableDelayedExpansion
title Hot Information Scanner
pushd "%~dp0"
if errorlevel 1 goto :failed
if not exist "requirements.txt" goto :missing_files
if not exist "run_local.py" goto :missing_files

".scanner-venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 goto :dependencies

call :find_python
if defined SCANNER_PYTHON goto :create_environment
echo Python was not found. Installing Python 3.12 for this user...
where winget.exe >nul 2>&1
if errorlevel 1 goto :missing_python
winget install --id Python.Python.3.12 --exact --source winget --scope user --accept-package-agreements --accept-source-agreements --disable-interactivity
if errorlevel 1 goto :missing_python
call :find_python
if not defined SCANNER_PYTHON goto :missing_python

:create_environment
echo Setting up the project environment...
%SCANNER_PYTHON% -m venv ".scanner-venv"
if errorlevel 1 goto :failed

:dependencies
echo Checking and installing project libraries...
powershell.exe -NoLogo -NoProfile -NonInteractive -Command "& '.\.scanner-venv\Scripts\python.exe' -m pip install --disable-pip-version-check -r 'requirements.txt'; exit $LASTEXITCODE"
if errorlevel 1 goto :failed

echo Starting the local site. Press Ctrl+C here to stop it.
".scanner-venv\Scripts\python.exe" "run_local.py"
if errorlevel 1 goto :failed
popd
exit /b 0

:find_python
set "SCANNER_PYTHON="
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=0"
set "SCANNER_INSTALLED_PYTHON=%LocalAppData%\Programs\Python\Python312\python.exe"
if exist "%SCANNER_INSTALLED_PYTHON%" (
    set SCANNER_PYTHON="%SCANNER_INSTALLED_PYTHON%"
    exit /b 0
)
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if not errorlevel 1 (
    set "SCANNER_PYTHON=py -3"
    exit /b 0
)
for /f "delims=" %%P in ('where python.exe 2^>nul ^| findstr /i /v /c:"WindowsApps"') do (
    "%%P" -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
    if not errorlevel 1 (
        set SCANNER_PYTHON="%%P"
        exit /b 0
    )
)
exit /b 1

:missing_python
echo Python 3.10 or newer is required. Install it from https://www.python.org/downloads/windows/ and run this file again.
goto :failed

:missing_files
echo Extract the whole project ZIP and run this file from the extracted folder.

:failed
echo The scanner could not start. Check the message above.
pause
exit /b 1
