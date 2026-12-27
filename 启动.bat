@echo off
chcp 65001 >nul
cd /d "%~dp0"
where pythonw.exe >nul 2>nul
if not errorlevel 1 (start "" pythonw "github_downloader.py" & exit /b 0)
where python.exe >nul 2>nul
if not errorlevel 1 (python "github_downloader.py" & exit /b 0)
echo 未找到 Python，请先安装 Python 3.10 以上版本并 pip install -r requirements.txt
pause
exit /b 1
