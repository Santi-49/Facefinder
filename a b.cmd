@echo off
title Facefinder
set "SELF=%~f0"
rem Lets the devices of the same wifi reach Facefinder in this computer, and nothing else
net session >nul 2>&1
if errorlevel 1 (
  echo Windows va a pedir permiso. Pulsa Si.
  powershell -NoProfile -Command "try { Start-Process -FilePath $env:SELF -Verb RunAs -ErrorAction Stop } catch { exit 1 }"
  if errorlevel 1 goto refused
  exit /b
)
set "EXE=%LOCALAPPDATA%\Programs\Facefinder\Facefinder.exe"
if not exist "%EXE%" for /d %%u in ("%SystemDrive%\Users\*") do if exist "%%u\AppData\Local\Programs\Facefinder\Facefinder.exe" set "EXE=%%u\AppData\Local\Programs\Facefinder\Facefinder.exe"
if not exist "%EXE%" goto missing
echo Dando permiso a Facefinder. Tarda unos segundos...
powershell -NoProfile -Command "Get-NetFirewallApplicationFilter | Where-Object { $_.Program -ieq $env:EXE } | Get-NetFirewallRule | Where-Object { $_.Direction -eq 'Inbound' -and $_.Action -eq 'Block' } | Disable-NetFirewallRule"
netsh advfirewall firewall delete rule name="Facefinder en casa" >nul 2>&1
netsh advfirewall firewall add rule name="Facefinder en casa" dir=in action=allow program="%EXE%" protocol=TCP localport=8123-8125 remoteip=localsubnet profile=any >nul
if errorlevel 1 goto failed
echo.
echo   LISTO. Ahora abre Facefinder, entra en Salvapantallas
echo   y pulsa "Poner fotos" en TV del salon.
goto end
:refused
echo.
echo   No se ha dado permiso. Vuelve a abrir este archivo y pulsa Si.
goto end
:missing
echo.
echo   No encuentro Facefinder en este ordenador.
goto end
:failed
echo.
echo   Windows no ha dejado cambiarlo. Haz una foto de esta pantalla.
:end
echo.
pause
