@echo off
set "TS=C:\Program Files\Tailscale\tailscale.exe"
"%TS%" serve --https=8443 off
echo.
"%TS%" serve status
pause
