@echo off
chcp 65001 >nul
title Drawing Bubble Workbench - Local Replica
cd /d "%~dp0mirror"

setlocal
set "PY="
call :try_python "%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe"
if not defined PY call :try_python "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY call :try_python "python"
if not defined PY (
  echo No Python environment with the required CAD libraries was found.
  exit /b 1
)
if /i "%~1"=="--check-cad" (
  echo CAD Python: %PY%
  exit /b 0
)

netstat -ano | findstr ":8899" | findstr "LISTENING" >nul
if %errorlevel%==0 (
  echo Service is already running. Opening the page...
  start "" "http://127.0.0.1:8899/app"
  timeout /t 2 >nul
  exit /b
)

start "Local Replica Server" /min "%PY%" server.py
timeout /t 2 >nul
start "" "http://127.0.0.1:8899/app"
echo Server started in the minimized window. Close that window to stop it.
echo If the page looks blank, just refresh once.
timeout /t 6 >nul
exit /b 0

:try_python
"%~1" -B -c "import ezdxf, pymupdf, rapidocr_onnxruntime, openpyxl, PIL" >nul 2>&1
if not errorlevel 1 set "PY=%~1"
exit /b 0
