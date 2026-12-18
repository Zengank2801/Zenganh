@echo off
title Day code len GitHub - Zengank2801/Zenganh
cd /d "%~dp0"
echo ========================================================
echo   DANG CAP NHAT & DAY CODE YEP 2027 LEN GITHUB...
echo   (Render se tu dong build lai sau 1-2 phut!)
echo ========================================================
git add .
git -c user.name="Zengank2801" -c user.email="zengank2801@users.noreply.github.com" commit -m "Cap nhat YEP 2027" >nul 2>&1
git push -u origin main
echo.
if %errorlevel%==0 (
    echo [THANH CONG!] Code moi da len https://github.com/Zengank2801/Zenganh
    echo Hay doi ~1-2 phut de Render tu dong cap nhat ban moi nhe!
) else (
    echo [CO LOI] Hay chup man hinh loi tren gui minh xem nhe!
)
pause
