@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 外贸猎客 · 中文可视化客户管理面板
set "DASH=%~dp0skills\trade-lead-hunter\scripts\dashboard.py"
if not exist "%DASH%" (
  echo [需修复] 找不到面板脚本：%DASH%
  pause
  exit /b 2
)

set "PY_FILE=%USERPROFILE%\.trade-lead-hunter\python_path.txt"
if defined TLH_HOME set "PY_FILE=%TLH_HOME%\python_path.txt"
if exist "%PY_FILE%" (
  set /p SAVED_PY=<"%PY_FILE%"
  call :try_py "%SAVED_PY%" %* && exit /b 0
)

call :try_py python %* && exit /b 0
call :try_py python3 %* && exit /b 0
call :try_py3 %* && exit /b 0

echo [需修复] 未检测到可用的 Python 3.9+，客户管理面板暂无法启动。
echo.
echo 下一步操作：
echo   1. 请访问 https://www.python.org/downloads/ 下载安装 Python 3.9+（勾选 Add Python to PATH）
echo   2. 或双击运行【一键安装.bat】让向导为您自动安装环境。
if "%TLH_NO_PAUSE%"=="" pause
exit /b 2

:try_py
set "CAND=%~1"
shift
call "%CAND%" -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>nul
if not %errorlevel%==0 exit /b 1
call "%CAND%" "%DASH%" %1 %2 %3 %4 %5 %6 %7 %8 %9
exit /b %errorlevel%

:try_py3
call py -3 -c "import sys; sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>nul
if not %errorlevel%==0 exit /b 1
call py -3 "%DASH%" %*
exit /b %errorlevel%
