# -*- coding: utf-8 -*-
"""一次性跑完所有自检。"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(HERE), "key_stats.py")

suite = [
    ("自检 selftest", [sys.executable, "-u", APP, "--selftest"]),
    ("真实按键捕获", [sys.executable, "-u", os.path.join(HERE, "_capture_test.py")]),
    ("鼠标捕获与托盘", [sys.executable, "-u", os.path.join(HERE, "_mouse_test.py")]),
    ("悬停与热键名字", [sys.executable, "-u", os.path.join(HERE, "_hover_test.py")]),
    ("编辑模式与缩放", [sys.executable, "-u", os.path.join(HERE, "_edit_test.py")]),
    ("鼠标编辑与窗口锁定", [sys.executable, "-u", os.path.join(HERE, "_mouse_edit_test.py")]),
    ("拖动无闪烁", [sys.executable, "-u", os.path.join(HERE, "_flicker_test.py")]),
    ("数据文件夹迁移", [sys.executable, "-u", os.path.join(HERE, "_data_dir_test.py")]),
    ("边界用例", [sys.executable, "-u", os.path.join(HERE, "_edge_test.py")]),
]

failed = []
for name, cmd in suite:
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", env=env)
    out = (p.stdout or "") + (p.stderr or "")
    print("=" * 60)
    print(name, "->", "OK" if p.returncode == 0 else "FAILED(%d)" % p.returncode)
    print(out.strip())
    if p.returncode != 0:
        failed.append(name)

print("=" * 60)
print("ALL OK" if not failed else "FAILED: " + ", ".join(failed))
sys.exit(1 if failed else 0)
