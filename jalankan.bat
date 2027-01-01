@echo off
cd /d "%~dp0"
py -3 -c "import PIL" 2>nul || py -3 -m pip install pillow
py -3 gow_tool.py
if errorlevel 1 pause
