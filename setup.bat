@echo off
set "VENV_DIR=.venv"
set "TARGET_VER=3.13"
set "PYTHON_CMD="

echo === 1. Checking for Python %TARGET_VER% ===
:: Check 1: Ask Windows Python Launcher (py) specifically for 3.13
py -%TARGET_VER% -c "import sys; sys.exit(0)" >nul 2>&1
if %errorlevel% equ 0 (
    set "PYTHON_CMD=py -%TARGET_VER%"
    echo Found Python %TARGET_VER% via Python Launcher.
    goto :SETUP_VENV
)

:: Check 2: Check if default 'python' on PATH is specifically version 3.13
python -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) else 1)" >nul 2>&1
if %errorlevel% equ 0 (
    set "PYTHON_CMD=python"
    echo Found Python %TARGET_VER% on system PATH.
    goto :SETUP_VENV
)

:: Fallback: Wrong version or no Python found -> Install 3.13 side-by-side
echo Python %TARGET_VER% not found. Installing Python %TARGET_VER%...
winget install -e --id Python.Python.%TARGET_VER% --accept-package-agreements --accept-source-agreements

:: Point directly to the newly installed Python 3.13
set "NEW_PYTHON=%LocalAppData%\Programs\Python\Python313\python.exe"
if not exist "%NEW_PYTHON%" (
    echo Installation finished, but terminal needs a restart. Please close and run setup.bat again.
    pause
    exit /b 1
)
set "PYTHON_CMD="%NEW_PYTHON%""

:SETUP_VENV
echo === 2. Setting up Virtual Environment ===
:: Check if an existing .venv was accidentally built with the wrong Python version
if exist "%VENV_DIR%\Scripts\python.exe" (
    "%VENV_DIR%\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 13) else 1)" >nul 2>&1
    if %errorlevel% neq 0 (
        echo Existing .venv has wrong Python version. Rebuilding...
        rmdir /s /q "%VENV_DIR%"
    )
)

if exist "%VENV_DIR%\Scripts\python.exe" (
    echo Valid Python %TARGET_VER% virtual environment already exists.
) else (
    echo Creating virtual environment with Python %TARGET_VER%...
    %PYTHON_CMD% -m venv "%VENV_DIR%"
)

echo === 3. Installing Requirements ===
"%VENV_DIR%\Scripts\python.exe" -m pip install --upgrade pip
if exist requirements.txt (
    "%VENV_DIR%\Scripts\pip.exe" install -r requirements.txt
) else (
    echo No requirements.txt found.
)

echo === Setup Complete! ===
pause
