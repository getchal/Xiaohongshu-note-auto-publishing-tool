@echo off
cd /d "%~dp0"
title 小红书发布台

set "PY=%~dp0.venv\Scripts\python.exe"
set "PORT=8765"
set "URL=http://127.0.0.1:%PORT%"

if not exist "%PY%" goto NOVENV

"%PY%" -c "import socket,sys; s=socket.socket(); sys.exit(0 if s.connect_ex(('127.0.0.1',%PORT%))==0 else 1)" >nul 2>&1
if %errorlevel%==0 goto ALREADY

echo.
echo   正在启动小红书发布台……
echo   地址：%URL%
echo   关闭这个窗口即可停止服务。
echo.
"%PY%" web.py --port %PORT%
if errorlevel 1 goto FAILED
exit /b 0

:ALREADY
echo.
echo   发布台已经在运行，正在打开浏览器……
start "" "%URL%"
exit /b 0

:NOVENV
echo.
echo   [错误] 没有找到虚拟环境 .venv
echo   请先按 README 安装依赖：
echo     uv venv --python 3.12 .venv
echo     uv pip install --python .venv/Scripts/python.exe -r requirements.txt
echo.
pause
exit /b 1

:FAILED
echo.
echo   [错误] 启动失败，上面是详细报错。
pause
exit /b 1
