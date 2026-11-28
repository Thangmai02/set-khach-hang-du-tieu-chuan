@echo off
chcp 65001 >nul
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (
  echo Chua tim thay Python. Cai Python 3, roi chay lai file nay.
  pause
  exit /b 1
)
python main.py --excel data\mau_khach_hang.xlsx
echo.
pause
