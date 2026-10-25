@echo off
chcp 65001 >nul
title GPT Signup Hybrid - Local Web UI

cd /d "%~dp0"

echo ==========================================
echo   Starting local web UI...
echo ==========================================
echo.

set "PY_EXE=.venv\Scripts\python.exe"
"%PY_EXE%" --version >nul 2>nul
if errorlevel 1 set "PY_EXE=..\.venv\Scripts\python.exe"

if not exist "%PY_EXE%" (
    echo [ERROR] Khong tim thay Python venv o thu muc ngoai.
    echo Hay chay setup.bat truoc.
    pause
    exit /b 1
)

"%PY_EXE%" scripts\check_gmail94_sdk.py
if errorlevel 1 (
    echo [ERROR] Gmail94 SDK chua san sang.
    echo Hay chay setup.bat hoac set GMAIL94_SDK_PATH.
    pause
    exit /b 1
)

"%PY_EXE%" scripts\check_multilogin_sdk.py
if errorlevel 1 (
    echo [ERROR] Multilogin SDK chua san sang.
    echo Hay chay setup.bat hoac set MULTILOGIN_SDK_PATH.
    pause
    exit /b 1
)

if not exist ".env" (
    if exist ".env.example" (
        echo Dang tao file .env tu .env.example...
        copy ".env.example" ".env" >nul
    ) else (
        echo [WARNING] Khong tim thay .env hoac .env.example
    )
)

echo.
echo Web UI se chay tai:
echo http://127.0.0.1:8083/
echo.
echo Neu trinh duyet khong tu mo, hay copy link tren.
echo.

start "" "http://127.0.0.1:8083/"

"%PY_EXE%" -m gpt_signup_hybrid web --host 127.0.0.1 --port 8083

pause
