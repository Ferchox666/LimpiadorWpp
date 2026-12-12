@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
title PhotoTinder - Fotos locales y Android
cd /d "%~dp0"
echo.
echo   PhotoTinder - Revision de fotos
echo   Carpetas locales / USB-MTP / Android-ADB
echo.
if not exist ".venv\Scripts\python.exe" (
    echo Preparando el entorno de Python...
    py -3 -m venv .venv
    if errorlevel 1 goto error
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto error
)
echo Abriendo la ventana. Los diagnosticos apareceran aqui.
".venv\Scripts\python.exe" app.py
if errorlevel 1 goto error
exit /b 0
:error
echo No se pudo iniciar. Revisa el error anterior y las instrucciones de README.md.
pause
exit /b 1
