@echo off
cd /d "%~dp0"
py -3 -m pip install pillow pyinstaller || goto gagal
py -3 -m PyInstaller --noconfirm --onefile --windowed --name GOWTextureTool gow_tool.py || goto gagal
echo.
echo Selesai: dist\GOWTextureTool.exe
pause
exit /b 0
:gagal
echo Build gagal.
pause
exit /b 1
