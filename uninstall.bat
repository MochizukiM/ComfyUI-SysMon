@echo off
chcp 65001 >nul
setlocal

echo ============================================
echo   ComfyUI-SysMon 卸载
echo ============================================
echo.

set "TARGET=D:\ComfyUI\ComfyUI\custom_nodes\ComfyUI-SysMon"

if exist "%TARGET%" (
    echo [信息] 删除节点目录: %TARGET%
    rmdir /s /q "%TARGET%"
    echo [完成] 已卸载。请重启 ComfyUI。
) else (
    echo [信息] 未找到安装目录，无需卸载。
)
pause
