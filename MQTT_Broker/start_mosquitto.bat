@echo off
setlocal
set "CONFIG=%~dp0faultwatch-mosquitto.conf"

if exist "C:\Program Files\mosquitto\mosquitto.exe" (
    "C:\Program Files\mosquitto\mosquitto.exe" -c "%CONFIG%" -v
    goto :eof
)

where mosquitto.exe >nul 2>&1
if %errorlevel%==0 (
    mosquitto.exe -c "%CONFIG%" -v
    goto :eof
)

echo.
echo Mosquitto was not found.
echo Install Mosquitto on Windows, then run this file again.
echo.
pause
