@echo off
setlocal
cd /d "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"
set "MKL_THREADING_LAYER=SEQUENTIAL"
set "OMP_NUM_THREADS=2"
set "PYTHON=python"
if exist ".venv\Scripts\python.exe" set "PYTHON=.venv\Scripts\python.exe"
if exist "D:\pythonenvs\envs\FLYSIM\python.exe" set "PYTHON=D:\pythonenvs\envs\FLYSIM\python.exe"
"%PYTHON%" -B -u -m regression %*
set "RC=%ERRORLEVEL%"
if "%~1"=="" if not defined CI pause
exit /b %RC%
