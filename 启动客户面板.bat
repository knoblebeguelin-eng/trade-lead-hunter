@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 外贸猎客 · 中文可视化客户管理面板
set "DASH=%~dp0skills\trade-lead-hunter\scripts\dashboard.py"
if not exist "%DASH%" (
  echo [需修复] 找不到面板脚本：%DASH%
  if "%TLH_NO_PAUSE%"=="" pause
  exit /b 2
)

set "PY_FILE=%USERPROFILE%\.trade-lead-hunter\python_path.txt"
if defined TLH_HOME set "PY_FILE=%TLH_HOME%\python_path.txt"
set "SAVED_PY="
if exist "%PY_FILE%" set /p SAVED_PY=<"%PY_FILE%"
set "FOUND_PY="
if defined SAVED_PY call :probe_py "%SAVED_PY%"
if not defined FOUND_PY call :probe_py python
if not defined FOUND_PY call :probe_py python3
if not defined FOUND_PY goto :try_py_launcher
call "%FOUND_PY%" "%DASH%" %*
exit /b %errorlevel%

:try_py_launcher
call py -3 -c "import sys; sys.exit(0 if sys.version_info[:2] in [(3,m) for m in range(9,40)] else 1)" >nul 2>nul
if not %errorlevel%==0 goto :no_python
call py -3 "%DASH%" %*
exit /b %errorlevel%

:no_python
echo [需修复] 未检测到可用的 Python 3.9+，客户管理面板暂无法启动。
echo.
echo 下一步操作：
echo   1. 请访问 https://www.python.org/downloads/ 下载安装 Python 3.9+（勾选 Add Python to PATH）
echo   2. 或双击运行【一键安装.bat】让向导为您自动安装环境。
if "%TLH_NO_PAUSE%"=="" pause
exit /b 2

:probe_py
call "%~1" -c "import sys; sys.exit(0 if sys.version_info[:2] in [(3,m) for m in range(9,40)] else 1)" >nul 2>nul
if %errorlevel%==0 set "FOUND_PY=%~1"
exit /b 0
