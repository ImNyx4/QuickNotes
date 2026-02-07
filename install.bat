@echo off
echo === QuickNotes Installer ===
echo.

:: Install Python dependencies
echo Installing dependencies...
pip install -r "%~dp0requirements.txt"
echo.

:: Register startup
echo Registering QuickNotes to start with Windows...
python "%~dp0quicknotes.py" --register-startup 2>nul
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v QuickNotes /t REG_SZ /d "pythonw.exe \"%~dp0quicknotes.py\"" /f >nul 2>&1
echo.

echo === Installation complete! ===
echo QuickNotes will now start with Windows.
echo You can also run it manually: python quicknotes.py
echo.
pause
