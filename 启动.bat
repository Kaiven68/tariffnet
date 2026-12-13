@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo 没有找到 python，请先安装 Python 3.8 或更高版本：https://www.python.org/downloads/
  echo 安装时记得勾选 "Add Python to PATH"
  echo.
  pause
  exit /b 1
)

echo.
echo   正在启动 TariffNet...
echo   浏览器会自动打开 http://127.0.0.1:8000
echo   关闭这个窗口即停止服务
echo.

start "" cmd /c "timeout /t 2 >nul & start http://127.0.0.1:8000"
python app.py

pause
