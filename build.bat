@echo off
REM 用**本项目自带**的 venv 打包 ScreenSniper（不依赖 LanRemote 或任何外部工程）
cd /d %~dp0
set PY="%CD%\.venv\Scripts\python.exe"
if not exist %PY% (
  echo [!] 找不到 %PY%
  echo     先建 venv：  python -m venv .venv
  echo     再装依赖：    .venv\Scripts\python.exe -m pip install PySide6 Pillow pyinstaller
  pause
  exit /b 1
)
%PY% -m PyInstaller build.spec --noconfirm
echo.
echo 产物：%CD%dist\ScreenSniper.exe
pause
