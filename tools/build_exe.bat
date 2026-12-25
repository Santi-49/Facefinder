@echo off
title Construir Facefinder.exe
cd /d "%~dp0\.."
echo Construyendo Facefinder.exe. Tarda unos minutos.
rem In its own environment, so it can be built while Facefinder is open
uv run --isolated --no-dev --with pyinstaller==6.22.3 pyinstaller tools\facefinder.spec --noconfirm --distpath dist --workpath build || (
    echo.
    echo No se ha podido construir. Copia el mensaje de arriba para ver que ha pasado.
    pause
    exit /b 1
)
echo.
echo Listo: esta en dist\Facefinder
explorer dist\Facefinder
