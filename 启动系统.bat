@echo off
chcp 65001 >nul 2>&1
cd /d "%~dp0"
title Crypto Quant System v2.0

echo.
echo  =====================================================
echo   Crypto Quant System v2.0  (FastAPI Web)
echo   URL  : http://localhost:8080
echo   Docs : http://localhost:8080/docs
echo   Press Ctrl+C to stop
echo  =====================================================
echo.

where python >nul 2>&1
if %errorlevel% neq 0 (
    echo  [ERROR] Python not found. Please install Python and add to PATH.
    pause
    exit /b 1
)

python -c "import fastapi, uvicorn" >nul 2>&1
if %errorlevel% neq 0 (
    echo  [INFO] Installing dependencies...
    pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/ --user -q
)

start /b cmd /c "timeout /t 3 /nobreak >nul 2>&1 && start http://localhost:8080"

python server.py

echo.
echo  Server stopped. Press any key to close...
pause >nul
