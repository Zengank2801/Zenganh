@echo off
title YEP 2027 - FATP-PE-EMD Stage App
cd /d "%~dp0"
echo ========================================================
echo   DANG DON PORT 8765 VA KHOI DONG APP YEP 2027...
echo   (Giu cua so den nay mo trong suot buoi tiec!)
echo ========================================================
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":8765 " ^| findstr "LISTENING"') do (
    taskkill /F /PID %%a >nul 2>&1
)
taskkill /F /IM cloudflared.exe >nul 2>&1
start "" cmd /c "timeout /t 2 >nul & start http://localhost:8765/"
python server.py
pause
