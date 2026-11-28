@echo off
setlocal EnableDelayedExpansion
REM ============================================================
REM  Build ECSuite.exe  (double-click this file)
REM  Usage:  build_exe.bat          -> single-file exe (dist\ECSuite.exe)
REM          build_exe.bat onedir   -> folder version, starts faster (dist\ECSuite\ECSuite.exe)
REM ============================================================
cd /d "%~dp0"

set MODE=--onefile
if /i "%~1"=="onedir" set MODE=--onedir

REM ---- pick a Python (3.10 - 3.13 recommended) ----
set PY=
for %%V in (3.12 3.11 3.13 3.10) do (
    if not defined PY (
        py -%%V -c "import sys" >nul 2>&1 && set PY=py -%%V
    )
)
if not defined PY (
    python -c "import sys" >nul 2>&1 && set PY=python
)
if not defined PY (
    echo [ERROR] No Python found. Install Python 3.11/3.12 from python.org first.
    pause & exit /b 1
)
echo Using Python: %PY%
%PY% --version

REM ---- clean virtual environment, so the exe only contains what it needs ----
if not exist ".venv_build\Scripts\python.exe" (
    echo Creating build environment .venv_build ...
    %PY% -m venv .venv_build || (echo [ERROR] venv creation failed & pause & exit /b 1)
)
set VPY=.venv_build\Scripts\python.exe

echo Installing dependencies (first time takes a few minutes) ...
%VPY% -m pip install --upgrade pip >nul
%VPY% -m pip install -r requirements.txt "pyinstaller>=6.0" || (echo [ERROR] pip install failed & pause & exit /b 1)

echo Checking that the calculation modules import correctly ...
%VPY% -c "import ecsuite.core.cv, ecsuite.core.eis_split, ecsuite.core.pipeline; print('core OK')" || (echo [ERROR] import test failed & pause & exit /b 1)

echo Building exe ...
%VPY% -m PyInstaller --noconfirm --clean %MODE% --windowed ^
    --name ECSuite ^
    --icon assets\app.ico ^
    --add-data "assets;assets" ^
    --paths . ^
    --collect-submodules pyDRTtools ^
    --collect-submodules ecsuite ^
    --collect-all cvxopt ^
    --hidden-import openpyxl ^
    --add-data "ecsuite\core\origin_script.py;ecsuite\core" ^
    --exclude-module tkinter ^
    --exclude-module PyQt6 --exclude-module PySide2 --exclude-module PySide6 ^
    --exclude-module IPython --exclude-module jupyter ^
    main.py || (echo [ERROR] PyInstaller failed & pause & exit /b 1)

echo.
echo ============================================================
if "%MODE%"=="--onefile" (
    echo  Done:  %CD%\dist\ECSuite.exe
) else (
    echo  Done:  %CD%\dist\ECSuite\ECSuite.exe   ^(copy the whole ECSuite folder^)
)
echo ============================================================
pause
