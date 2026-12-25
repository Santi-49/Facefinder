@echo off
title Facefinder
cd /d "%~dp0"
set "PATH=%PATH%;%USERPROFILE%\.local\bin;%LOCALAPPDATA%\Microsoft\WinGet\Links"
where uv >nul 2>nul || (
    echo Falta uv, el programa que instala lo que necesita Facefinder.
    echo Pulsa una tecla para instalarlo, o cierra esta ventana.
    pause >nul
    winget install --id astral-sh.uv --exact
)
where uv >nul 2>nul || (
    echo No se ha podido instalar uv. Mira https://docs.astral.sh/uv
    pause
    exit /b 1
)
if not exist "..\Facefinder.lnk" powershell -NoProfile -Command "$here = (Get-Location).Path; $s = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path (Split-Path $here) 'Facefinder.lnk')); $s.TargetPath = Join-Path $here 'Facefinder.bat'; $s.WorkingDirectory = $here; $s.IconLocation = Join-Path $here 'src\facefinder\static\facefinder.ico'; $s.Save()"
if not exist .venv echo La primera vez tarda unos minutos.
echo Abriendo Facefinder...
uv sync --inexact --no-dev || (
    echo.
    echo No se ha podido preparar. Copia el mensaje de arriba para ver que ha pasado.
    pause
    exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m facefinder app
timeout /t 5 >nul
