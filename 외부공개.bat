@echo off
set "TS=C:\Program Files\Tailscale\tailscale.exe"
"%TS%" funnel --bg 5640
echo.
"%TS%" funnel status
pause
