# GitHub 源码下载器 v0.0.1

输入 GitHub 仓库链接，即可高速下载并解压源码的桌面工具（Python + Tkinter，单文件 GUI）。

## 功能

- **ZIP 源码下载**：内置 14 个国内镜像 + 直连，自动按历史速度排序，6 秒内低于 150KB/s 的慢源自动切换
- **Git Clone**：可指定本机 git 路径
- **Releases 下载**：可按 Windows / Linux / macOS 平台筛选最新 Release 资源
- **本地代理**：可选填代理；留空时自动探测常见本地代理端口（Clash 7890 / v2rayN 10809 等）
- **分支**：支持 `/tree/分支` 链接自动识别；不填分支时自动检测默认分支
- **进度/日志**：进度条、实时日志、下载源与速率显示
- **统一版本管理**：版本号在 `version.py` 中维护（当前 `v0.0.1`）

## 运行

```bash
pip install -r requirements.txt
python github_downloader.py
```

Windows 下可双击 `启动.bat`（无控制台窗口）。

## 打包为 exe

双击 `打包.bat`（需要 PyInstaller），产物在 `dist/GitHub下载器.exe`。

## 文件说明

| 文件 | 说明 |
| --- | --- |
| `github_downloader.py` | 主程序（GUI + 镜像/代理/测速下载引擎） |
| `version.py` | 版本号统一管理 |
| `github_downloader.spec` | PyInstaller 打包配置 |
| `requirements.txt` | 依赖（requests） |
| `打包.bat` / `打包说明.md` | 一键打包脚本与说明 |
| `1.ico` | 程序图标 |
| `启动.bat` | Windows 启动脚本 |
