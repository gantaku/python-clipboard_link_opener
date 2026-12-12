@echo off
setlocal
pushd "%~dp0" || exit /b 1

echo ========================================
echo Clipboard Link Opener - Build Script
echo ========================================
echo.

echo [1/2] Installing dependencies...
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo ERROR: Failed to install dependencies
    goto failed
)
echo.

echo [2/2] Building exe file...
python -m PyInstaller ^
    --onefile ^
    --windowed ^
    --name clipboard_link_opener ^
    --distpath build ^
    --workpath build\pyinstaller ^
    --specpath build ^
    --hidden-import pystray._win32 ^
    --noconfirm ^
    run.py
if errorlevel 1 (
    echo ERROR: Build failed
    goto failed
)
echo.

if not exist build\clipboard_link_opener.exe (
    echo ERROR: exe file was not generated
    goto failed
)
echo SUCCESS: build\clipboard_link_opener.exe
popd
exit /b 0

:failed
popd
pause
exit /b 1
