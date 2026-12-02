@echo off
chcp 65001 >nul
setlocal EnableExtensions
title NetEnv_Lab Host Gateway (PC)
cd /d "%~dp0.."

REM ================================================================
REM  NetEnv_Lab PC gateway launcher
REM  Default: auto-detect COM port, HTTP port 8765.
REM
REM  To pin a COM port, remove "REM" on the next line and edit it:
REM set "COM_PORT=COM5"
REM
REM  To run the no-hardware demo, remove "REM" on the next line:
REM set "EXTRA_ARGS=--simulate"
REM ================================================================

set "COM_PORT="
set "EXTRA_ARGS="
set "PORT_ARG="
if defined COM_PORT set "PORT_ARG=--port %COM_PORT%"

where python >nul 2>nul
if errorlevel 1 (
    echo.
    echo [ERROR] "python" was not found in PATH.
    echo         Install Python 3.9+ or edit this .bat to use the full python.exe path.
    echo.
    pause
    exit /b 1
)

echo Starting NetEnv_Lab host gateway ...
echo   command: python host\gateway.py %PORT_ARG% --http-port 8765 %EXTRA_ARGS%
echo.
python host\gateway.py %PORT_ARG% --http-port 8765 %EXTRA_ARGS%

echo.
echo Gateway exited. Press any key to close this window.
pause >nul
endlocal
