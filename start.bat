@echo off
setlocal
cd /d "%~dp0"

rem 可选参数：start.bat --no-open 只启动不自动打开浏览器
set "OPEN_FLAG=--open"
if /i "%~1"=="--no-open" set "OPEN_FLAG="

rem 1) 查找 Python：优先项目虚拟环境，其次 PATH 中所有 python，选第一个依赖齐全的
set "PY="
set "PY_READY="
call :try_python ".venv\Scripts\python.exe"
call :try_python "venv\Scripts\python.exe"
for /f "delims=" %%i in ('where python 2^>nul') do (
  echo %%i | findstr /i "WindowsApps" >nul || call :try_python "%%i"
)
call :try_python "python3"

if not defined PY (
  echo [错误] 未找到 Python 3.10+，请先安装 Python 并勾选 "Add python.exe to PATH"
  pause
  exit /b 1
)

rem 2) 依赖检查：选中的解释器缺依赖时自动安装
if not defined PY_READY (
  echo [提示] 检测到缺少运行依赖，正在为 %PY% 自动安装 ...
  "%PY%" -m pip install playwright PyYAML ruamel.yaml fastapi uvicorn --disable-pip-version-check -q
  if errorlevel 1 (
    echo [错误] 依赖安装失败，请手动执行: "%PY%" -m pip install playwright PyYAML ruamel.yaml fastapi uvicorn
    pause
    exit /b 1
  )
)

rem 3) 若服务已在运行，直接打开浏览器
"%PY%" -c "import socket,sys;from publisher.config import load_config,resolve_web_bind;h,p=resolve_web_bind(load_config());s=socket.socket();s.settimeout(0.5);sys.exit(0 if s.connect_ex(('127.0.0.1',p))==0 else 1)" >nul 2>nul
if not errorlevel 1 goto already_running

rem 4) 启动 Web 工作台（端口取 config.yaml 的 web.port）
echo 正在启动 Web 工作台 ...
"%PY%" -m publisher web %OPEN_FLAG%
if errorlevel 1 (
  echo.
  echo [错误] 启动失败，请查看上方报错信息。
  pause
)
exit /b 0

:already_running
echo Web 工作台已在运行，正在打开浏览器 ...
if not defined OPEN_FLAG exit /b 0
"%PY%" -c "import webbrowser;from publisher.config import load_config,resolve_web_bind,web_browse_url;h,p=resolve_web_bind(load_config());webbrowser.open(web_browse_url(h,p))"
exit /b 0

:try_python
if defined PY_READY goto :eof
set "CAND=%~1"
if not "%CAND%"=="python3" if not exist "%CAND%" goto :eof
"%CAND%" -c "import uvicorn, fastapi, playwright, yaml, ruamel.yaml" >nul 2>nul
if not errorlevel 1 (
  set "PY=%CAND%"
  set "PY_READY=1"
  goto :eof
)
if not defined PY (
  "%CAND%" -c "import sys" >nul 2>nul
  if not errorlevel 1 set "PY=%CAND%"
)
goto :eof
