@echo off
chcp 65001 >nul
echo ========================================
echo GitHub 下载器打包脚本
echo ========================================
echo.

echo [1/4] 检查 PyInstaller...
pip show pyinstaller >nul 2>&1
if %errorlevel% neq 0 (
    echo PyInstaller 未安装，正在安装...
    pip install -i https://pypi.tuna.tsinghua.edu.cn/simple pyinstaller
) else (
    echo ✓ PyInstaller 已安装
)

echo.
echo [2/4] 检查依赖包...
pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt

echo.
echo [3/4] 开始打包...
echo 正在使用 PyInstaller 打包，请稍候...
pyinstaller --clean github_downloader.spec

echo.
echo [4/4] 检查打包结果...
if exist "dist\GitHub下载器.exe" (
    echo ========================================
    echo ✓ 打包成功！
    echo ========================================
    echo 可执行文件位置: dist\GitHub下载器.exe
    echo.
    pause
) else (
    echo ========================================
    echo ✗ 打包失败！
    echo ========================================
    echo 请检查错误信息
    echo.
    pause
)
