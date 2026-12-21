@echo off
chcp 65001 >nul
setlocal

echo ============================================
echo   ComfyUI-SysMon 依赖安装
echo ============================================
echo.

REM 优先使用 ComfyUI 根目录的便携 Python（D:\ComfyUI\python\python.exe）
set "PY=D:\ComfyUI\python\python.exe"
if exist "%PY%" (
    echo [信息] 使用便携 Python: %PY%
    goto :install
)

REM 其次尝试系统 Python
where python >nul 2>&1
if %errorlevel%==0 (
    set "PY=python"
    echo [信息] 使用系统 Python
    goto :install
)

echo [错误] 未找到 Python 解释器。请手动运行:
echo   python -m pip install -r requirements.txt
pause
exit /b 1

:install
echo [信息] 安装依赖...
"%PY%" -m pip install -r "%~dp0requirements.txt"
if %errorlevel%==0 (
    echo.
    echo [完成] 依赖安装成功。请重启 ComfyUI 以加载节点。
) else (
    echo.
    echo [提示] 部分依赖安装失败，节点仍可加载，缺失指标会显示 N/A。
)
pause
