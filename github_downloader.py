#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
GitHub 项目下载器
提供图形界面，支持从 GitHub 下载完整项目（git clone 或下载 ZIP）
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import requests
import os
import subprocess
import threading
import re
import zipfile
import io
import json
import sys
import time

try:
    from version import APP_NAME, APP_VERSION, APP_TITLE
except Exception:
    APP_NAME, APP_VERSION, APP_TITLE = "GitHub 项目下载器", "v0.0.1", "GitHub 项目下载器 v0.0.1"

# ---- 国内加速镜像 / 本地代理 / 历史测速（移植自 GitHub源码下载器 gh_dl.py） ----
GITHUB_MIRRORS = [
    ("ghproxy.imciel.com", "https://ghproxy.imciel.com/"),
    ("edgeone.gh-proxy.com", "https://edgeone.gh-proxy.com/"),
    ("hk.gh-proxy.com", "https://hk.gh-proxy.com/"),
    ("github.ednovas.xyz", "https://github.ednovas.xyz/"),
    ("gh-proxy.org", "https://gh-proxy.org/"),
    ("xsadwsd.kdns.fr", "https://xsadwsd.kdns.fr/"),
    ("tvv.tw", "https://tvv.tw/"),
    ("gh-proxy.com", "https://gh-proxy.com/"),
    ("github.tbap.top", "https://github.tbap.top/"),
    ("ghproxy.felicity.land", "https://ghproxy.felicity.land/"),
    ("gh.geekertao.top", "https://gh.geekertao.top/"),
    ("ghfast.top", "https://ghfast.top/"),
    ("ghproxy.net", "https://ghproxy.net/"),
    ("ghproxy.cn", "https://ghproxy.cn/"),
    ("直连", ""),
]
try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

STATS_PATH = os.path.join(os.path.expanduser("~"), ".gh_dl_stats.json")
MIN_SPEED = 150 * 1024     # 下载超过 GRACE 秒后仍低于此速度，判定该源太慢、换源
GRACE = 6.0
SKIP_BELOW = 50 * 1024     # 历史速度低于此值的源，下次直接跳过
COMMON_PROXY_PORTS = (7890, 7891, 1080, 10809, 10808, 8889, 2080, 8118, 1087, 8080)


class SlowSource(Exception):
    def __init__(self, msg, speed=0.0):
        self.speed = speed
        super().__init__(msg)


class DownloadCancelled(Exception):
    pass


def load_stats():
    try:
        with open(STATS_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        return {k: float(v) for k, v in raw.items() if isinstance(v, (int, float))}
    except Exception:
        return {}


def save_stats(stats):
    try:
        with open(STATS_PATH, "w", encoding="utf-8") as f:
            json.dump(stats, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def detect_local_proxy(timeout=0.25):
    """并发扫一遍常见本地代理端口（Clash 7890 / v2rayN 10809 / SSR 1080 …）。"""
    import socket
    from concurrent.futures import ThreadPoolExecutor

    def alive(port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout):
                return f"http://127.0.0.1:{port}"
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=len(COMMON_PROXY_PORTS)) as ex:
        for r in ex.map(alive, COMMON_PROXY_PORTS):
            if r:
                return r
    return None


def verify_proxy(proxy, timeout=5):
    try:
        r = requests.get("https://github.com/", timeout=timeout, stream=True, verify=False,
                         proxies={"http": proxy, "https": proxy})
        r.close()
        return True
    except Exception:
        return False


def _probe_url(url, proxies=None, timeout=6):
    """快速判断源是否可用（只读 1 字节，不消耗流量）。"""
    try:
        with requests.get(url, stream=True, timeout=timeout, verify=False,
                          proxies=proxies) as r:
            if r.status_code != 200:
                return False
            if "text/html" in (r.headers.get("content-type") or "").lower():
                return False
            next(r.iter_content(1), b"")
            return True
    except Exception:
        return False


def _download_stream(url, dest_path, proxies, log, progress, should_stop, allow_abort):
    """下载到 dest_path；太慢抛 SlowSource，用户点停止抛 DownloadCancelled。"""
    started = time.time()
    with requests.get(url, stream=True, timeout=30, verify=False, proxies=proxies) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length", 0))
        done = 0
        with open(dest_path, "wb") as f:
            for chunk in r.iter_content(chunk_size=131072):
                if should_stop and should_stop():
                    raise DownloadCancelled()
                f.write(chunk)
                done += len(chunk)
                elapsed = time.time() - started
                if progress:
                    progress(done, total)
                if allow_abort and elapsed > GRACE and (total == 0 or done < total) \
                        and done / elapsed < MIN_SPEED:
                    raise SlowSource(f"仅 {done / elapsed / 1024:.0f} KB/s", done / elapsed)
    return done, time.time() - started


def download_file_smart(original_url, dest_path, proxies=None, log=None, progress=None,
                        should_stop=None, expect_zip=False):
    """镜像/直连智能下载：按历史速度排序 → 探测可用性 → 下载，太慢自动换源。

    返回 (字节数, 耗时秒, 使用的源名)。用户取消抛 DownloadCancelled，全部失败抛 RequestException。
    """
    log = log or (lambda m: None)
    stats = load_stats()
    mirrors = sorted(GITHUB_MIRRORS, key=lambda m: -stats.get(m[0], 100 * 1024))
    errors = []
    for idx, (name, prefix) in enumerate(mirrors):
        is_last = idx == len(mirrors) - 1
        abortable = not is_last
        if abortable and idx > 0 and stats.get(name, 1e9) < SKIP_BELOW:
            log(f"跳过 {name}（上次只有 {stats[name] / 1024:.0f} KB/s）")
            continue
        url = (prefix + original_url) if prefix else original_url
        if not _probe_url(url, proxies):
            errors.append(f"{name}: 不可用")
            continue
        log(f"下载源：{name}" + ("" if abortable else "（最后一个，不再切换）"))
        try:
            size, elapsed = _download_stream(url, dest_path, proxies, log, progress,
                                             should_stop, abortable)
            if expect_zip and not zipfile.is_zipfile(dest_path):
                raise ValueError("拿到的不是有效 zip（疑似镜像错误页）")
            stats[name] = size / max(elapsed, 0.1)
            save_stats(stats)
            return size, elapsed, name
        except DownloadCancelled:
            raise
        except SlowSource as e:
            log(f"{name} 太慢（{e}），换下一个源…")
            if e.speed:
                stats[name] = e.speed
                save_stats(stats)
            errors.append(f"{name}: {e}")
        except Exception as e:
            log(f"{name} 失败：{e}")
            errors.append(f"{name}: {e}")
        try:
            os.remove(dest_path)
        except OSError:
            pass
    raise requests.exceptions.RequestException("所有下载源均失败：" + "；".join(errors[-3:]))


def resource_path(relative_path):
    """
    获取资源文件的绝对路径
    处理 PyInstaller 打包后的路径问题
    """
    try:
        # PyInstaller 创建临时文件夹并将路径存储在 _MEIPASS 中
        base_path = sys._MEIPASS
    except Exception:
        # 如果不是打包后的程序，使用脚本所在目录
        base_path = os.path.dirname(os.path.abspath(__file__))
    
    return os.path.join(base_path, relative_path)

def get_script_dir():
    """
    获取脚本所在目录（用于配置文件等）
    """
    if getattr(sys, 'frozen', False):
        # 打包后的程序
        return os.path.dirname(sys.executable)
    else:
        # 开发环境
        return os.path.dirname(os.path.abspath(__file__))

class GitHubDownloaderApp:
    def __init__(self, root):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("700x680")
        self.root.resizable(True, True)
        
        # 设置窗口图标
        icon_path = resource_path('1.ico')
        if os.path.exists(icon_path):
            try:
                self.root.iconbitmap(icon_path)
            except Exception as e:
                print(f"无法加载图标: {e}")

        # 配置文件路径
        script_dir = get_script_dir()
        self.config_file = os.path.join(script_dir, 'config.json')

        # 加载配置
        self.config = self.load_config()

        # 变量
        self.url_var = tk.StringVar()
        downloads_dir = os.path.join(script_dir, 'downloads')
        self.save_path_var = tk.StringVar(value=self.config.get('save_path', downloads_dir))
        self.branch_var = tk.StringVar()
        self.download_method = tk.StringVar(value=self.config.get('download_method', 'zip'))
        self.proxy_var = tk.StringVar(value=self.config.get('proxy', ''))
        self.git_path_var = tk.StringVar(value=self.config.get('git_path', ''))
        self.use_git_clone = tk.BooleanVar(value=False)  # 是否使用 Git Clone
        self.use_zip_download = tk.BooleanVar(value=True)  # 是否使用 ZIP 下载
        self.use_source_code = tk.BooleanVar(value=True)  # 是否下载源代码
        self.use_releases = tk.BooleanVar(value=False)  # 是否下载 Releases
        self.use_windows = tk.BooleanVar(value=True)  # 是否筛选 Windows
        self.use_linux = tk.BooleanVar(value=False)  # 是否筛选 Linux
        self.use_macos = tk.BooleanVar(value=False)  # 是否筛选 macOS
        self.is_downloading = False  # 是否正在下载
        self.should_stop = False  # 是否应该停止下载
        self.active_threads = 0  # 活跃线程数量

        # 创建界面
        self.create_widgets()

        # 程序退出时保存配置
        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

    def load_config(self):
        """加载配置文件"""
        default_config = {
            'save_path': '',
            'download_method': 'zip',
            'proxy': '',
            'git_path': ''
        }
        try:
            if os.path.exists(self.config_file):
                with open(self.config_file, 'r', encoding='utf-8') as f:
                    return {**default_config, **json.load(f)}
        except Exception as e:
            print(f"加载配置失败: {e}")
        return default_config

    def save_config(self):
        """保存配置文件"""
        config = {
            'save_path': self.save_path_var.get(),
            'download_method': self.download_method.get(),
            'proxy': self.proxy_var.get(),
            'git_path': self.git_path_var.get()
        }
        try:
            with open(self.config_file, 'w', encoding='utf-8') as f:
                json.dump(config, f, indent=4, ensure_ascii=False)
        except Exception as e:
            print(f"保存配置失败: {e}")

    def manual_save_config(self):
        """手动保存配置"""
        self.save_config()
        messagebox.showinfo("保存配置", "✅ 配置已成功保存！")

    def on_closing(self):
        """程序关闭时的处理"""
        self.save_config()
        self.root.destroy()

    def create_widgets(self):
        # 设置窗口样式
        style = ttk.Style()
        style.theme_use('clam')
        style.configure('TFrame', background='#ffffff')
        style.configure('TLabel', background='#ffffff', font=('Microsoft YaHei UI', 9))
        style.configure('TButton', font=('Microsoft YaHei UI', 9, 'bold'), padding=6)
        style.configure('Header.TLabel', font=('Microsoft YaHei UI', 11, 'bold'), foreground='#ffffff', background='#4a90e2')
        style.configure('TNotebook', background='#ffffff', borderwidth=0)
        style.configure('TNotebook.Tab', font=('Microsoft YaHei UI', 9, 'bold'), padding=[12, 6])
        style.configure('TProgressbar', thickness=12)
        style.configure('TLabelFrame', background='#ffffff', borderwidth=1)
        style.configure('TLabelFrame.Label', background='#ffffff', foreground='#333333', font=('Microsoft YaHei UI', 9, 'bold'))
        
        # 自定义按钮样式
        style.configure('Primary.TButton', font=('Microsoft YaHei UI', 9, 'bold'), padding=8, foreground='#ffffff')
        style.map('Primary.TButton', background=[('active', '#357abd'), ('pressed', '#2868c')])
        style.configure('Success.TButton', font=('Microsoft YaHei UI', 9, 'bold'), padding=8, foreground='#ffffff')
        style.map('Success.TButton', background=[('active', '#28a745'), ('pressed', '#1e7e34')])
        style.configure('Danger.TButton', font=('Microsoft YaHei UI', 9, 'bold'), padding=8, foreground='#ffffff')
        style.map('Danger.TButton', background=[('active', '#dc3545'), ('pressed', '#bd2130')])
        style.configure('Info.TButton', font=('Microsoft YaHei UI', 9, 'bold'), padding=8, foreground='#ffffff')
        style.map('Info.TButton', background=[('active', '#17a2b8'), ('pressed', '#117a8b')])
        
        self.root.configure(bg='#f5f5f5')
        
        # 主框架
        mainframe = ttk.Frame(self.root, padding="12")
        mainframe.grid(row=0, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)

        # 顶部导航栏
        nav_frame = tk.Frame(mainframe, bg='#4a90e2', height=40)
        nav_frame.grid(row=0, column=0, columnspan=2, sticky=(tk.W, tk.E), pady=(0, 10))
        nav_frame.grid_propagate(False)

        title_label = tk.Label(nav_frame, text="📦 GitHub 下载器", font=('Microsoft YaHei UI', 12, 'bold'), 
                            bg='#4a90e2', fg='#ffffff')
        title_label.pack(side=tk.LEFT, padx=15, pady=8)

        tk.Label(nav_frame, text=APP_VERSION, font=('Microsoft YaHei UI', 9),
                 bg='#4a90e2', fg='#dceaff').pack(side=tk.RIGHT, padx=15)

        # 创建标签页
        notebook = ttk.Notebook(mainframe)
        notebook.grid(row=1, column=0, columnspan=2, sticky=(tk.W, tk.E, tk.N, tk.S), pady=(0, 8))

        # ====== 快速下载标签页 ======
        quick_frame = ttk.Frame(notebook, padding="12")
        notebook.add(quick_frame, text="⚡ 快速")

        # 仓库信息
        ttk.Label(quick_frame, text="仓库 URL:", font=('Microsoft YaHei UI', 9, 'bold')).grid(row=0, column=0, sticky=tk.W, pady=3)
        url_entry = ttk.Entry(quick_frame, textvariable=self.url_var, width=65, font=('Microsoft YaHei UI', 9))
        url_entry.grid(row=0, column=1, sticky=(tk.W, tk.E), pady=3, padx=(8, 0))

        ttk.Label(quick_frame, text="保存目录:", font=('Microsoft YaHei UI', 9, 'bold')).grid(row=1, column=0, sticky=tk.W, pady=3)
        path_entry = ttk.Entry(quick_frame, textvariable=self.save_path_var, width=55, font=('Microsoft YaHei UI', 9))
        path_entry.grid(row=1, column=1, sticky=(tk.W, tk.E), pady=3, padx=(8, 0))
        browse_btn = ttk.Button(quick_frame, text="📁", command=self.browse_folder, width=4)
        browse_btn.grid(row=1, column=2, padx=(5, 0), pady=3)

        ttk.Label(quick_frame, text="分支:", font=('Microsoft YaHei UI', 9, 'bold')).grid(row=2, column=0, sticky=tk.W, pady=3)
        branch_entry = ttk.Entry(quick_frame, textvariable=self.branch_var, width=35, font=('Microsoft YaHei UI', 9))
        branch_entry.grid(row=2, column=1, sticky=tk.W, pady=3, padx=(8, 0))
        detect_btn = ttk.Button(quick_frame, text="🔍", command=self.detect_branch, width=4)
        detect_btn.grid(row=2, column=2, padx=(5, 0), pady=3)

        # 下载选项
        ttk.Separator(quick_frame, orient=tk.HORIZONTAL).grid(row=3, column=0, columnspan=3, sticky=(tk.W, tk.E), pady=8)

        ttk.Label(quick_frame, text="下载方式:", font=('Microsoft YaHei UI', 9, 'bold')).grid(row=4, column=0, sticky=tk.W, pady=3)
        method_frame = ttk.Frame(quick_frame)
        method_frame.grid(row=4, column=1, columnspan=2, sticky=tk.W, pady=3, padx=(8, 0))
        ttk.Checkbutton(method_frame, text="Git Clone", variable=self.use_git_clone).grid(row=0, column=0, sticky=tk.W, padx=(0, 15))
        ttk.Checkbutton(method_frame, text="ZIP 下载", variable=self.use_zip_download).grid(row=0, column=1, sticky=tk.W)

        ttk.Label(quick_frame, text="下载类型:", font=('Microsoft YaHei UI', 9, 'bold')).grid(row=5, column=0, sticky=tk.W, pady=3)
        type_frame = ttk.Frame(quick_frame)
        type_frame.grid(row=5, column=1, columnspan=2, sticky=tk.W, pady=3, padx=(8, 0))
        ttk.Checkbutton(type_frame, text="源代码", variable=self.use_source_code).grid(row=0, column=0, sticky=tk.W, padx=(0, 15))
        ttk.Checkbutton(type_frame, text="安装包", variable=self.use_releases).grid(row=0, column=1, sticky=tk.W)

        ttk.Label(quick_frame, text="目标平台:", font=('Microsoft YaHei UI', 9, 'bold')).grid(row=6, column=0, sticky=tk.W, pady=3)
        platform_frame = ttk.Frame(quick_frame)
        platform_frame.grid(row=6, column=1, columnspan=2, sticky=tk.W, pady=3, padx=(8, 0))
        ttk.Checkbutton(platform_frame, text="Windows", variable=self.use_windows).grid(row=0, column=0, sticky=tk.W, padx=(0, 10))
        ttk.Checkbutton(platform_frame, text="Linux", variable=self.use_linux).grid(row=0, column=1, sticky=tk.W, padx=(0, 10))
        ttk.Checkbutton(platform_frame, text="macOS", variable=self.use_macos).grid(row=0, column=2, sticky=tk.W)

        # ====== 高级设置标签页 ======
        advanced_frame = ttk.Frame(notebook, padding="12")
        notebook.add(advanced_frame, text="⚙️ 高级")

        ttk.Label(advanced_frame, text="代理地址:", font=('Microsoft YaHei UI', 9, 'bold')).grid(row=0, column=0, sticky=tk.W, pady=3)
        proxy_entry = ttk.Entry(advanced_frame, textvariable=self.proxy_var, width=50, font=('Microsoft YaHei UI', 9))
        proxy_entry.grid(row=0, column=1, sticky=(tk.W, tk.E), pady=3, padx=(8, 0))
        ttk.Label(advanced_frame, text="(留空不使用)", font=('Microsoft YaHei UI', 8)).grid(row=0, column=2, sticky=tk.W, pady=3, padx=(8, 0))

        ttk.Label(advanced_frame, text="Git 路径:", font=('Microsoft YaHei UI', 9, 'bold')).grid(row=1, column=0, sticky=tk.W, pady=3)
        git_path_entry = ttk.Entry(advanced_frame, textvariable=self.git_path_var, width=50, font=('Microsoft YaHei UI', 9))
        git_path_entry.grid(row=1, column=1, sticky=(tk.W, tk.E), pady=3, padx=(8, 0))
        git_help_btn = ttk.Button(advanced_frame, text="❓", command=self.show_git_path_help, width=4)
        git_help_btn.grid(row=1, column=2, padx=(5, 0), pady=3)

        # ====== 操作按钮 ======
        button_frame = tk.Frame(mainframe, bg='#f5f5f5')
        button_frame.grid(row=2, column=0, columnspan=2, pady=(0, 8))

        download_btn = tk.Button(button_frame, text="▶ 开始下载", command=self.start_download, 
                           bg='#28a745', fg='#ffffff', font=('Microsoft YaHei UI', 9, 'bold'), 
                           padx=20, pady=6, relief=tk.FLAT, cursor='hand2')
        download_btn.grid(row=0, column=0, padx=5)

        stop_btn = tk.Button(button_frame, text="■ 停止", command=self.stop_download, 
                        bg='#dc3545', fg='#ffffff', font=('Microsoft YaHei UI', 9, 'bold'), 
                        padx=20, pady=6, relief=tk.FLAT, cursor='hand2')
        stop_btn.grid(row=0, column=1, padx=5)

        save_btn = tk.Button(button_frame, text="💾 保存", command=self.manual_save_config, 
                         bg='#17a2b8', fg='#ffffff', font=('Microsoft YaHei UI', 9, 'bold'), 
                         padx=20, pady=6, relief=tk.FLAT, cursor='hand2')
        save_btn.grid(row=0, column=2, padx=5)

        # ====== 进度条 ======
        progress_frame = ttk.Frame(mainframe)
        progress_frame.grid(row=3, column=0, columnspan=2, sticky=(tk.W, tk.E), pady=(0, 8))
        progress_frame.columnconfigure(1, weight=1)

        ttk.Label(progress_frame, text="进度:", font=('Microsoft YaHei UI', 9, 'bold')).grid(row=0, column=0, sticky=tk.W, pady=3)
        self.progress = ttk.Progressbar(progress_frame, orient=tk.HORIZONTAL, mode='determinate')
        self.progress.grid(row=0, column=1, sticky=(tk.W, tk.E), pady=3, padx=(8, 0))

        # ====== 下载链接 ======
        url_frame = ttk.LabelFrame(mainframe, text="🔗 下载链接", padding="8")
        url_frame.grid(row=4, column=0, columnspan=2, sticky=(tk.W, tk.E), pady=(0, 8))
        url_frame.columnconfigure(0, weight=1)

        self.download_url_text = tk.Text(url_frame, height=3, wrap=tk.WORD, font=('Microsoft YaHei UI', 8))
        self.download_url_text.grid(row=0, column=0, sticky=(tk.W, tk.E))
        self.download_url_text.insert(tk.END, "下载链接将显示在这里...")
        self.download_url_text.config(state=tk.DISABLED, bg='#fafafa')

        # ====== 日志 ======
        log_frame = ttk.LabelFrame(mainframe, text="📋 下载日志", padding="8")
        log_frame.grid(row=5, column=0, columnspan=2, sticky=(tk.W, tk.E, tk.N, tk.S))
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        mainframe.rowconfigure(5, weight=1)

        self.log_text = tk.Text(log_frame, wrap=tk.WORD, height=18, font=('Microsoft YaHei UI', 8))
        self.log_text.grid(row=0, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))

        scrollbar = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        scrollbar.grid(row=0, column=1, sticky=(tk.N, tk.S))
        self.log_text.config(yscrollcommand=scrollbar.set)

    def browse_folder(self):
        """选择保存目录"""
        directory = filedialog.askdirectory(initialdir=self.save_path_var.get())
        if directory:
            self.save_path_var.set(directory)

    def log(self, message):
        """向日志区域追加信息（线程安全）"""
        def _append():
            self.log_text.insert(tk.END, message + "\n")
            self.log_text.see(tk.END)
        self.root.after(0, _append)

    def set_progress(self, value):
        """设置进度条（线程安全）"""
        def _set():
            self.progress['value'] = value
        self.root.after(0, _set)

    def show_git_path_help(self):
        """显示 Git 路径查找帮助"""
        help_text = """如何查找 Git 路径：

方法一：使用命令行（推荐）
1. 按 Win+R，输入 cmd，回车
2. 在命令行中输入：where git
3. 复制显示的路径（例如：D:\\Git\\bin\\git.exe）
4. 粘贴到 Git 路径输入框中

方法二：手动查找
1. 打开文件资源管理器
2. 查找以下常见位置：
   - D:\\Git\\bin\\git.exe
   - C:\\Program Files\\Git\\bin\\git.exe
   - C:\\Program Files (x86)\\Git\\bin\\git.exe
3. 找到后复制完整路径到输入框

方法三：留空自动检测
如果 Git 安装在常见位置，可以直接留空，
程序会自动检测 Git 路径。"""
        messagebox.showinfo("Git 路径查找帮助", help_text)

    def stop_download(self):
        """停止下载"""
        if self.active_threads > 0:
            self.should_stop = True
            self.log("正在停止下载...")
            # 不阻塞主线程，让下载线程自己检测停止标志并退出
            # 使用定时器检查线程是否已停止
            self.check_threads_stopped()
        else:
            self.log("没有正在进行的下载")
    
    def check_threads_stopped(self):
        """检查线程是否已停止（非阻塞）"""
        if self.active_threads == 0:
            self.log("✓ 所有下载已停止")
        else:
            # 继续检查，最多检查10次（每次间隔500ms）
            if hasattr(self, '_stop_check_count'):
                self._stop_check_count += 1
            else:
                self._stop_check_count = 1
            
            if self._stop_check_count <= 20:  # 最多检查20次（10秒）
                self.root.after(500, self.check_threads_stopped)
            else:
                self.log("⚠ 部分下载仍在运行中")
                self._stop_check_count = 0

    def update_download_url_text(self, urls):
        """更新下载链接显示框（线程安全）"""
        def _update():
            self.download_url_text.config(state=tk.NORMAL)
            self.download_url_text.delete(1.0, tk.END)
            for url in urls:
                self.download_url_text.insert(tk.END, url + "\n")
            self.download_url_text.config(state=tk.DISABLED)
        self.root.after(0, _update)

    def detect_branch(self):
        """检测默认分支"""
        url = self.url_var.get().strip()
        if not url:
            messagebox.showerror("错误", "请输入仓库 URL")
            return

        owner, repo = self.parse_github_url(url)
        if not owner or not repo:
            messagebox.showerror("错误", "无法解析仓库信息，请检查 URL 格式")
            return

        self.log(f"正在检测仓库 {owner}/{repo} 的默认分支...")
        def detect():
            branch = self.get_default_branch(owner, repo)
            self.root.after(0, lambda: self.branch_var.set(branch))
            self.log(f"检测到默认分支: {branch}")
        threading.Thread(target=detect, daemon=True).start()

    def parse_github_url(self, url):
        """解析 GitHub URL，返回 (owner, repo) 或 (None, None)"""
        # 支持 https://github.com/owner/repo 或 https://github.com/owner/repo.git
        # 支持 git@github.com:owner/repo.git
        pattern = r'(?:https?://github\.com/|git@github\.com:)([^/]+)/([^/.]+)(?:\.git)?/?$'
        match = re.match(pattern, url.strip())
        if match:
            return match.groups()
        return None, None

    def get_default_branch(self, owner, repo):
        """通过 GitHub API 获取默认分支"""
        api_url = f"https://api.github.com/repos/{owner}/{repo}"
        try:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            proxy = self.proxy_var.get().strip()
            proxies = None
            if proxy:
                proxies = {'http': proxy, 'https': proxy}
            resp = requests.get(api_url, timeout=5, verify=False, proxies=proxies)
            if resp.status_code == 200:
                return resp.json().get('default_branch', 'main')
        except Exception as e:
            self.log(f"API 请求失败: {e}")
        return 'main'  # 降级为 main

    def start_download(self):
        """开始下载（在子线程中执行）"""
        # 检查是否有活跃线程，如果有则提示用户
        if self.active_threads > 0:
            messagebox.showwarning("警告", "当前下载仍在运行，请先停止")
            return
        
        if self.is_downloading:
            messagebox.showwarning("警告", "正在下载中，请先停止当前下载")
            return
        
        self.is_downloading = True
        self.should_stop = False
        
        url = self.url_var.get().strip()
        save_dir = self.save_path_var.get().strip()
        branch = self.branch_var.get().strip()

        if not url:
            messagebox.showerror("错误", "请输入仓库 URL")
            return
        if not save_dir:
            messagebox.showerror("错误", "请选择保存目录")
            return
        if not os.path.isdir(save_dir):
            os.makedirs(save_dir, exist_ok=True)
            self.log(f"创建保存目录: {save_dir}")

        owner, repo = self.parse_github_url(url)
        if not owner or not repo:
            messagebox.showerror("错误", "无法解析仓库信息，请检查 URL 格式")
            return

        # 检查是否选择了至少一种下载方式
        use_git = self.use_git_clone.get()
        use_zip = self.use_zip_download.get()
        use_source = self.use_source_code.get()
        use_releases = self.use_releases.get()
        
        if not use_git and not use_zip:
            messagebox.showerror("错误", "请至少选择一种下载方式（Git Clone 或 ZIP）")
            return
        if not use_source and not use_releases:
            messagebox.showerror("错误", "请至少选择一种下载类型（源代码或 Releases）")
            return

        # 清空日志
        self.log_text.delete(1.0, tk.END)
        self.set_progress(0)

        # 支持 https://github.com/o/r/tree/分支 这种链接，自动带出分支
        if not branch:
            tree_match = re.search(r"github\.com/[^/]+/[^/]+/tree/([^\s/?#]+)", url)
            if tree_match:
                branch = tree_match.group(1)
                self.branch_var.set(branch)
                self.log(f"从链接中识别到分支: {branch}")

        # 如果分支未指定，则检测默认分支
        if not branch:
            self.log("分支未指定，正在检测默认分支...")
            branch = self.get_default_branch(owner, repo)
            self.branch_var.set(branch)
            self.log(f"使用默认分支: {branch}")

        # 收集平台选择
        platforms = []
        if self.use_windows.get():
            platforms.append('windows')
        if self.use_linux.get():
            platforms.append('linux')
        if self.use_macos.get():
            platforms.append('macos')
        
        if not platforms:
            platforms = ['windows', 'linux', 'macos']  # 默认所有平台

        # 启动下载任务
        if use_source:
            if use_git:
                self.log("准备使用 Git Clone 下载源代码...")
                self.active_threads += 1
                thread = threading.Thread(target=self.git_clone_task, args=(url, save_dir), daemon=True)
                thread.start()
            if use_zip:
                self.log("准备下载 ZIP 源代码...")
                self.active_threads += 1
                thread = threading.Thread(target=self.download_zip_task, args=(owner, repo, branch, save_dir), daemon=True)
                thread.start()
        
        if use_releases:
            self.log("准备下载 Releases...")
            self.active_threads += 1
            thread = threading.Thread(target=self.download_releases_task, args=(owner, repo, platforms, save_dir), daemon=True)
            thread.start()

    def git_clone_task(self, repo_url, save_dir):
        """执行 git clone 的任务（在子线程中运行）"""
        try:
            if self.should_stop:
                self.log("下载已停止")
                self.active_threads -= 1
                if self.active_threads == 0:
                    self.is_downloading = False
                return
            
            # 优先使用用户指定的 Git 路径
            git_exe = self.git_path_var.get().strip()
            
            # 如果用户没有指定，则尝试自动检测
            if not git_exe:
                common_git_paths = [
                    r'D:\Git\bin\git.exe',
                    r'D:\Git\cmd\git.exe',
                    r'C:\Program Files\Git\bin\git.exe',
                    r'C:\Program Files (x86)\Git\bin\git.exe',
                    r'C:\Users\{}\AppData\Local\Programs\Git\bin\git.exe'.format(os.environ.get('USERNAME', '')),
                    r'C:\Program Files\Git\cmd\git.exe',
                    r'C:\Program Files (x86)\Git\cmd\git.exe',
                ]
                for git_path in common_git_paths:
                    if os.path.exists(git_path):
                        git_exe = git_path
                        self.log(f"自动检测到 Git 路径: {git_exe}")
                        break
                else:
                    self.log("未找到 Git，尝试使用系统默认路径...")
                    git_exe = 'git'
            else:
                self.log(f"使用用户指定的 Git 路径: {git_exe}")
            
            proxy = self.proxy_var.get().strip()
            git_args = [git_exe, 'clone', '--progress']
            if proxy:
                git_args.extend(['-c', f'http.proxy={proxy}', '-c', f'https.proxy={proxy}'])
            git_args.append(repo_url)
            
            self.log(f"执行命令: {' '.join(git_args)}")
            self.log("开始克隆仓库，请稍候...")
            
            process = subprocess.Popen(
                git_args,
                cwd=save_dir,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                universal_newlines=True,
                bufsize=1
            )
            
            # 模拟进度条动画
            progress_value = 0
            import time
            last_update = time.time()
            
            for line in process.stdout:
                if self.should_stop:
                    self.log("正在停止 Git clone...")
                    process.terminate()
                    process.wait(timeout=5)
                    self.log("Git clone 已停止")
                    self.set_progress(0)
                    self.active_threads -= 1
                    if self.active_threads == 0:
                        self.is_downloading = False
                    return
                line = line.strip()
                if line:
                    self.log(line)
                    # 更新进度条动画
                    current_time = time.time()
                    if current_time - last_update > 0.5:  # 每0.5秒更新一次
                        progress_value = (progress_value + 10) % 90 + 10  # 在10-100之间循环
                        self.set_progress(progress_value)
                        last_update = current_time
            
            process.wait()
            if process.returncode == 0:
                self.set_progress(100)
                owner, repo = self.parse_github_url(repo_url)
                if owner and repo:
                    clone_path = os.path.join(save_dir, repo)
                    self.log("=" * 50)
                    self.log("✅ Git clone 成功完成！")
                    self.log(f"📁 仓库已克隆到: {clone_path}")
                    self.log("=" * 50)
                else:
                    self.log("=" * 50)
                    self.log("✅ Git clone 成功完成！")
                    self.log("=" * 50)
                self.active_threads -= 1
                if self.active_threads == 0:
                    self.is_downloading = False
            else:
                self.set_progress(0)
                self.log("=" * 50)
                self.log(f"❌ Git clone 失败！")
                self.log(f"📋 返回码: {process.returncode}")
                self.log("💡 可能的原因:")
                self.log("   1. 网络连接问题，请检查网络或代理设置")
                self.log("   2. 仓库 URL 不正确，请检查 URL 格式")
                self.log("   3. 权限问题，请确认是否有访问权限")
                self.log("   4. 磁盘空间不足")
                self.log("=" * 50)
                self.active_threads -= 1
                if self.active_threads == 0:
                    self.is_downloading = False
        except FileNotFoundError:
            self.log("❌ 错误：系统中未找到 git 命令，请在 Git 路径输入框中指定 Git 的完整路径。")
            self.active_threads -= 1
            if self.active_threads == 0:
                self.is_downloading = False
        except Exception as e:
            self.log(f"❌ 发生异常：{e}")
            self.set_progress(0)
            self.active_threads -= 1
            if self.active_threads == 0:
                self.is_downloading = False

    def resolve_proxies(self):
        """代理设置：用户填的优先，否则自动探测本地代理。"""
        proxy = self.proxy_var.get().strip()
        if not proxy:
            if not hasattr(self, "_auto_proxy"):
                self._auto_proxy = detect_local_proxy()
                if self._auto_proxy and not verify_proxy(self._auto_proxy):
                    self._auto_proxy = ""
                if self._auto_proxy:
                    self.log(f"检测到本地代理 {self._auto_proxy}，已自动启用")
            proxy = self._auto_proxy
        if not proxy:
            return None
        return {"http": proxy, "https": proxy}

    def _zip_progress(self, downloaded, total):
        if total:
            self.set_progress(int(100 * downloaded / total))
            if downloaded % (10 * 1024 * 1024) < 131072:
                self.log(f"已下载 {downloaded / 1024 / 1024:.2f} MB / {total / 1024 / 1024:.2f} MB")

    def download_zip_task(self, owner, repo, branch, save_dir):
        """执行下载 ZIP 并解压的任务（在子线程中运行）"""
        local_path = os.path.join(save_dir, f"{repo}-{branch}.zip")
        try:
            if self.should_stop:
                self.log("下载已停止")
                self.active_threads -= 1
                if self.active_threads == 0:
                    self.is_downloading = False
                return

            zip_url = f"https://github.com/{owner}/{repo}/archive/refs/heads/{branch}.zip"
            proxies = self.resolve_proxies()
            self.update_download_url_text([zip_url])
            self.log(f"开始下载: {zip_url}")

            size, elapsed, used_source = download_file_smart(
                zip_url, local_path, proxies=proxies, log=self.log,
                progress=self._zip_progress, should_stop=lambda: self.should_stop,
                expect_zip=True)
            self.log(f"下载完成：{size / 1024 / 1024:.2f} MB，用时 {elapsed:.1f} 秒，"
                     f"来源 {used_source}（{size / 1024 / max(elapsed, 0.1):.0f} KB/s）")

            self.log("下载完成，开始解压...")
            with zipfile.ZipFile(local_path, 'r') as zip_ref:
                zip_ref.extractall(save_dir)
            os.remove(local_path)
            extract_path = os.path.join(save_dir, f"{repo}-{branch}")
            self.log("=" * 50)
            self.log("✅ 下载并解压成功完成！")
            self.log(f"📁 文件已保存到: {extract_path}")
            self.log("=" * 50)
            self.set_progress(100)
            self.active_threads -= 1
            if self.active_threads == 0:
                self.is_downloading = False

        except DownloadCancelled:
            self.log("下载已停止")
            if os.path.exists(local_path):
                try:
                    os.remove(local_path)
                except OSError:
                    pass
            self.set_progress(0)
            self.active_threads -= 1
            if self.active_threads == 0:
                self.is_downloading = False
        except requests.exceptions.RequestException as e:
            self.set_progress(0)
            self.log("=" * 50)
            self.log("❌ 下载失败！")
            self.log(f"📋 错误信息: {e}")
            self.log("💡 可能的原因:")
            self.log("   1. 网络连接问题，请检查网络或代理设置")
            self.log("   2. 仓库不存在或已被删除")
            self.log("   3. 分支名称不正确")
            self.log("   4. GitHub 服务暂时不可用")
            self.log("=" * 50)
            self.active_threads -= 1
            if self.active_threads == 0:
                self.is_downloading = False
        except zipfile.BadZipFile:
            self.set_progress(0)
            self.log("=" * 50)
            self.log("❌ 解压失败！")
            self.log("📋 下载的文件不是有效的 ZIP 文件")
            self.log("=" * 50)
            self.active_threads -= 1
            if self.active_threads == 0:
                self.is_downloading = False
        except Exception as e:
            self.set_progress(0)
            self.log("=" * 50)
            self.log("❌ 发生异常！")
            self.log(f"📋 错误信息: {e}")
            self.log("=" * 50)
            self.active_threads -= 1
            if self.active_threads == 0:
                self.is_downloading = False

    def download_releases_task(self, owner, repo, platforms, save_dir):
        """下载 Releases 安装包的任务（在子线程中运行）"""
        api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        
        try:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
            proxy = self.proxy_var.get().strip()
            proxies = None
            if proxy:
                proxies = {'http': proxy, 'https': proxy}
            
            self.log(f"正在获取 {owner}/{repo} 的最新 Release...")
            resp = requests.get(api_url, timeout=10, verify=False, proxies=proxies)
            resp.raise_for_status()
            release_data = resp.json()
            
            tag_name = release_data.get('tag_name', 'unknown')
            self.log(f"找到最新 Release: {tag_name}")
            
            assets = release_data.get('assets', [])
            self.log(f"找到 {len(assets)} 个文件")
            
            if not assets:
                self.log("=" * 50)
                self.log("❌ 未找到任何 Release 文件")
                self.log("💡 该仓库可能没有发布任何 Release")
                self.log("=" * 50)
                self.set_progress(0)
                return
            
            # 根据平台筛选文件
            # 改进匹配逻辑：优先匹配明确的平台名称，然后再匹配文件扩展名
            platform_keywords = {
                'windows': {
                    'primary': ['windows', 'win32', 'win64'],
                    'secondary': ['.exe', '.msi']
                },
                'linux': {
                    'primary': ['linux'],
                    'secondary': ['.deb', '.rpm', '.AppImage', '.tar.gz', '.tar.bz2', '.tgz']
                },
                'macos': {
                    'primary': ['macos', 'mac', 'darwin'],
                    'secondary': ['.dmg', '.pkg']
                }
            }
            
            self.log(f"目标平台: {', '.join(platforms)}")
            
            # 为每个平台查找匹配的文件
            selected_assets = []
            for platform in platforms:
                keywords = platform_keywords.get(platform, {})
                primary_keywords = keywords.get('primary', [])
                secondary_keywords = keywords.get('secondary', [])
                self.log(f"搜索 {platform} 平台，关键词: {primary_keywords + secondary_keywords}")
                
                # 优先匹配主要关键词（平台名称）
                for asset in assets:
                    asset_name = asset.get('name', '').lower()
                    matched = False
                    
                    # 先检查主要关键词
                    for keyword in primary_keywords:
                        if keyword in asset_name:
                            selected_assets.append((platform, asset))
                            self.log(f"✓ {platform}: {asset.get('name', '')}")
                            matched = True
                            break
                    
                    if matched:
                        break
                
                # 如果没有匹配到主要关键词，再检查次要关键词（文件扩展名）
                if not any(p == platform for p, a in selected_assets):
                    for asset in assets:
                        asset_name = asset.get('name', '').lower()
                        matched = False
                        
                        for keyword in secondary_keywords:
                            if keyword in asset_name:
                                # 检查是否已经被其他平台的主要关键词匹配
                                already_matched = False
                                for other_platform, other_asset in selected_assets:
                                    if other_asset == asset:
                                        already_matched = True
                                        break
                                
                                if not already_matched:
                                    selected_assets.append((platform, asset))
                                    self.log(f"✓ {platform}: {asset.get('name', '')}")
                                    matched = True
                                    break
                        
                        if matched:
                            break
            
            if not selected_assets:
                self.log("=" * 50)
                self.log(f"❌ 未找到适合任何平台的文件")
                self.log("💡 可用的文件:")
                for asset in assets:
                    self.log(f"   - {asset.get('name', '')}")
                self.log("=" * 50)
                self.set_progress(0)
                return
            
            # 下载所有选中的文件
            total_downloads = len(selected_assets)
            
            # 收集所有下载链接并显示
            download_urls = [asset.get('browser_download_url') for platform, asset in selected_assets]
            self.update_download_url_text(download_urls)
            
            for idx, (platform, asset) in enumerate(selected_assets):
                download_url = asset.get('browser_download_url')
                file_name = asset.get('name')
                local_path = os.path.join(save_dir, file_name)
                
                self.log(f"开始下载 [{idx + 1}/{total_downloads}]: {file_name}")
                
                try:
                    size, elapsed, used_source = download_file_smart(
                        download_url, local_path, proxies=proxies, log=self.log,
                        progress=self._zip_progress, should_stop=lambda: self.should_stop)
                    self.log(f"下载完成：{size / 1024 / 1024:.2f} MB，用时 {elapsed:.1f} 秒，来源 {used_source}")
                except DownloadCancelled:
                    self.log("下载已停止")
                    if os.path.exists(local_path):
                        try:
                            os.remove(local_path)
                        except OSError:
                            pass
                    self.set_progress(0)
                    self.active_threads -= 1
                    if self.active_threads == 0:
                        self.is_downloading = False
                    return
                
                self.log(f"✓ 下载完成: {file_name}")
            
            self.log("=" * 50)
            self.log(f"✅ 全部下载完成！共下载 {total_downloads} 个文件")
            self.log("=" * 50)
            self.set_progress(100)
            self.active_threads -= 1
            if self.active_threads == 0:
                self.is_downloading = False
            
        except requests.exceptions.RequestException as e:
            self.set_progress(0)
            self.log("=" * 50)
            self.log(f"❌ 获取 Release 信息失败！")
            self.log(f"📋 错误信息: {e}")
            self.log("💡 可能的原因:")
            self.log("   1. 网络连接问题，请检查网络或代理设置")
            self.log("   2. 仓库不存在或已被删除")
            self.log("   3. 该仓库没有发布任何 Release")
            self.log("   4. GitHub 服务暂时不可用")
            self.log("=" * 50)
            self.active_threads -= 1
            if self.active_threads == 0:
                self.is_downloading = False
        except Exception as e:
            self.set_progress(0)
            self.log("=" * 50)
            self.log(f"❌ 发生异常！")
            self.log(f"📋 错误信息: {e}")
            self.log("=" * 50)
            self.active_threads -= 1
            if self.active_threads == 0:
                self.is_downloading = False

def main():
    root = tk.Tk()
    app = GitHubDownloaderApp(root)
    root.mainloop()

if __name__ == "__main__":
    main()