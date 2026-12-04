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

REM ---- clean virtual environment, so the exe only contains what it needs ----
set VPY=.venv_build\Scripts\python.exe
if exist "%VPY%" goto have_venv

REM ---- pick a Python (3.10 - 3.13). Call py.exe / python.exe explicitly: a plain "py" can
REM ---- resolve to a stray py.py on PATH instead of the Python launcher.
set PY=
for %%V in (3.12 3.11 3.13 3.10) do (
    if not defined PY (
        py.exe -%%V -c "import sys" >nul 2>&1 && set PY=py.exe -%%V
    )
)
if not defined PY (
    python.exe -c "import sys; assert sys.version_info >= (3, 10)" >nul 2>&1 && set PY=python.exe
)
if not defined PY (
    echo [ERROR] No Python found. Install Python 3.11/3.12 from python.org first.
    pause & exit /b 1
)
echo Using Python: %PY%
%PY% --version
echo Creating build environment .venv_build ...
%PY% -m venv .venv_build || (echo [ERROR] venv creation failed & pause & exit /b 1)

:have_venv
echo Build environment:
"%VPY%" --version

echo Installing dependencies (first time takes a few minutes) ...
%VPY% -m pip install --upgrade pip >nul
%VPY% -m pip install -r requirements.txt "pyinstaller>=6.0" || (echo [ERROR] pip install failed & pause & exit /b 1)

echo Checking that the calculation modules import correctly ...
%VPY% -c "import ecsuite.core.cv, ecsuite.core.eis_split, ecsuite.core.pipeline; print('core OK')" || (echo [ERROR] import test failed & pause & exit /b 1)

echo Building exe ...
if "%MODE%"=="--onedir" (set ECSUITE_ONEDIR=1) else (set ECSUITE_ONEDIR=)
%VPY% -m PyInstaller --noconfirm --clean ECSuite.spec || (echo [ERROR] PyInstaller failed & pause & exit /b 1)

echo Self-test of the built program ...
if "%MODE%"=="--onefile" (set EXE=dist\ECSuite.exe) else (set EXE=dist\ECSuite\ECSuite.exe)
start "" /wait "%EXE%" --selftest "%TEMP%\ecsuite_selftest.txt"
type "%TEMP%\ecsuite_selftest.txt" | findstr /b "SELFTEST"
findstr /b /c:"SELFTEST OK" "%TEMP%\ecsuite_selftest.txt" >nul || (echo [ERROR] self-test failed, see %TEMP%\ecsuite_selftest.txt & pause & exit /b 1)

echo.
echo ============================================================
if "%MODE%"=="--onefile" (
    echo  Done:  %CD%\dist\ECSuite.exe
) else (
    echo  Done:  %CD%\dist\ECSuite\ECSuite.exe   ^(copy the whole ECSuite folder^)
)
echo ============================================================
pause
