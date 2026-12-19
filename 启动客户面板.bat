@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 外贸猎客 · 中文可视化客户管理面板
if not exist "%~dp0trade-leads" mkdir "%~dp0trade-leads"

where python >nul 2>nul
if %errorlevel%==0 (
  python "%~dp0skills\trade-lead-hunter\scripts\dashboard.py" --root "%~dp0trade-leads" %*
  goto :end
)
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 "%~dp0skills\trade-lead-hunter\scripts\dashboard.py" --root "%~dp0trade-leads" %*
  goto :end
)
echo [提示] 未检测到 Python 3.9+，请先双击运行【一键安装.bat】完成环境安装。
pause
:end
