# -*- coding: utf-8 -*-
"""
把 key_stats.py 打包成单文件 exe（不需要目标机器装 Python）。

用法：
    python 测试/build_exe.py

产物：
    构建/按键统计.exe   ← 拷走这一个文件就能用
"""
import os
import shutil
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(BASE, "key_stats.py")
ICON = os.path.join(BASE, "whale.ico")
NAME = "按键统计"
OUT_DIR = os.path.join(BASE, "构建")
BUILD_DIR = os.path.join(BASE, "构建_临时")


def main():
    if not os.path.exists(APP):
        print("找不到 key_stats.py：%s" % APP)
        return 1
    for d in (OUT_DIR, BUILD_DIR):
        shutil.rmtree(d, ignore_errors=True)

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",              # 单文件
        "--windowed",             # 不弹控制台（GUI 程序）
        "--name", NAME,
        "--distpath", OUT_DIR,
        "--workpath", BUILD_DIR,
        "--specpath", BUILD_DIR,
        # tkinter 有时会被漏掉，显式带上更保险
        "--hidden-import", "tkinter",
        "--hidden-import", "tkinter.filedialog",
        "--hidden-import", "sqlite3",
        "--exclude-module", "numpy",
        "--exclude-module", "pandas",
        "--exclude-module", "PIL",
        "--exclude-module", "matplotlib",
        "--exclude-module", "PyInstaller",
    ]
    if os.path.exists(ICON):
        cmd += ["--icon", ICON]
    cmd.append(APP)

    print("开始打包……")
    print(" ".join('"%s"' % c if " " in c else c for c in cmd))
    rc = subprocess.call(cmd)
    if rc != 0:
        print("打包失败，返回码 %d" % rc)
        return rc

    exe = os.path.join(OUT_DIR, NAME + ".exe")
    if not os.path.exists(exe):
        print("没找到产物：%s" % exe)
        return 1
    size_mb = os.path.getsize(exe) / (1024.0 * 1024.0)
    print("\n完成：%s" % exe)
    print("大小：%.1f MB" % size_mb)
    print("把这个 exe 单独拷到任意目录就能用；首次运行会在旁边生成 keyboard 文件夹。")
    # 顺手把源码说明也放进去，方便一起拷走
    for extra in ("README.md",):
        src = os.path.join(BASE, extra)
        if os.path.exists(src):
            shutil.copy2(src, os.path.join(OUT_DIR, extra))
    shutil.rmtree(BUILD_DIR, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
