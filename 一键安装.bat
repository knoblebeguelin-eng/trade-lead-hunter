@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Trade Lead Hunter - 外贸猎客一键安装向导
if "%~1"=="" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -Interactive
  echo.
  pause
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
)
