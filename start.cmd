@echo off
setlocal
pushd "%~dp0"
chcp 65001 >nul
set "PYTHONUTF8=1"
set "QQ_CHAT_EXIT=1"

if not exist "config.toml" copy "config.example.toml" "config.toml" >nul
if not exist ".venv\Scripts\python.exe" (
    py -3 -m venv .venv
    if errorlevel 1 goto finish
)

".venv\Scripts\python.exe" -c "import importlib.util,sys,websockets.asyncio.client; sys.exit(importlib.util.find_spec('rapidocr_onnxruntime') is None)" 2>nul
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 goto finish
)

".venv\Scripts\python.exe" qq_chat.py %*
set "QQ_CHAT_EXIT=%ERRORLEVEL%"

:finish
if "%~1"=="" pause
popd
exit /b %QQ_CHAT_EXIT%
