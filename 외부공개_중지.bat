@echo off
set "TS=C:\Program Files\Tailscale\tailscale.exe"
"%TS%" funnel --https=443 off
echo.
"%TS%" funnel status
pause
