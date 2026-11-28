@echo off
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (
  echo Chua tim thay Python. Cai Python 3, sau do chay lai file nay.
  pause
  exit /b 1
)
python v9_app.py
if errorlevel 1 (
  echo.
  echo App chua mo duoc. Doc dong loi o tren.
  pause
)
