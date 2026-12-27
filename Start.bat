@echo off
setlocal
cd /d "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONIOENCODING=utf-8"
set "MKL_THREADING_LAYER=SEQUENTIAL"
set "OMP_NUM_THREADS=2"
set "PYTHON=python"
if exist "D:\pythonenvs\envs\FLYSIM\python.exe" set "PYTHON=D:\pythonenvs\envs\FLYSIM\python.exe"
if exist ".venv\Scripts\python.exe" set "PYTHON=.venv\Scripts\python.exe"
"%PYTHON%" -B -u server.py
if errorlevel 1 pause
