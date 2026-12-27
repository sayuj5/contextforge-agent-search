@echo off
setlocal
cd /d "%~dp0"
title ContextForge local demo
if not exist ".venv\Scripts\python.exe" (
    echo Set up the Python environment as described in README.md first.
    goto failed
)
if not exist "frontend\dist\index.html" (
    if not exist "frontend\node_modules\.bin\vite.cmd" (
        call npm.cmd --prefix frontend ci
        if errorlevel 1 goto failed
    )
    call npm.cmd --prefix frontend run build
    if errorlevel 1 goto failed
)
".venv\Scripts\python.exe" -m scripts.demo_ui --browser
if errorlevel 1 goto failed
exit /b 0

:failed
echo Could not start ContextForge. Check the messages above.
pause
exit /b 1
