@echo off
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (
  echo Chua tim thay Python. Cai Python 3, sau do chay lai file nay.
  pause
  exit /b 1
)
echo Dang cai cong cu dong goi...
python -m pip install pyinstaller
if errorlevel 1 (
  echo Khong cai duoc PyInstaller.
  pause
  exit /b 1
)
echo Dang xuat file exe...
python -m PyInstaller --noconfirm --clean --windowed --name GiaiDoanInbox --collect-all playwright --hidden-import browsers --hidden-import pancake_client --hidden-import connections --hidden-import store --hidden-import secrets_store --hidden-import greenlet --hidden-import parallel_inbox app_gui.py
if errorlevel 1 (
  echo Xuat exe that bai.
  pause
  exit /b 1
)
copy /y "Cach-dung.txt" "dist\GiaiDoanInbox\Cach-dung.txt" >nul
echo.
echo Da xuat: dist\GiaiDoanInbox\GiaiDoanInbox.exe
echo Copy ca thu muc dist\GiaiDoanInbox. Khong copy browser_data cua may nay.
pause
