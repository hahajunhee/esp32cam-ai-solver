@echo off
set "TS=C:\Program Files\Tailscale\tailscale.exe"
"%TS%" serve --bg --https=8443 5641
echo.
"%TS%" serve status
pause
