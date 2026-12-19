@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Trade Lead Hunter - 外贸猎客一键安装向导
if not "%~1"=="" goto :non_interactive

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -Interactive
set "EC=%errorlevel%"
echo.
pause
exit /b %EC%

:non_interactive
powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0install.ps1" %* < nul
exit /b %errorlevel%
