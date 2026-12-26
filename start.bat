@echo off
chcp 65001 >nul
setlocal
title MashCut 混剪台
set PYTHONUTF8=1
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo   [MashCut] 没有找到 Python。请先安装 Python 3.10 或更新版本，并勾选 "Add python.exe to PATH"。
  echo   下载地址：https://www.python.org/downloads/
  echo.
  pause
  exit /b 1
)

python -c "import PIL" >nul 2>nul
if errorlevel 1 (
  echo   [MashCut] 首次运行，正在安装图片处理组件 Pillow...
  python -m pip install "Pillow>=10.0"
  if errorlevel 1 echo   [提示] Pillow 安装失败，片头标题将不可用，其他功能仍可继续使用。
)

where yt-dlp >nul 2>nul
if errorlevel 1 (
  python -c "import yt_dlp" >nul 2>nul
  if errorlevel 1 (
    echo   [MashCut] 正在安装链接解析组件 yt-dlp...
    python -m pip install -U yt-dlp
    if errorlevel 1 echo   [提示] yt-dlp 安装失败，仍可使用本地原片导入。
  )
)

python run.py %*
if errorlevel 1 (
  echo.
  echo   MashCut 已退出，请查看上方提示。
  pause
)
