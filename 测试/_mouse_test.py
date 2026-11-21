# -*- coding: utf-8 -*-
"""鼠标捕获 + 托盘 + 关闭隐藏 的实测。"""
import ctypes
import os
import sys
import time
from ctypes import wintypes

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import tkinter as tk

import key_stats as K

results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print("%s %s %s" % ("PASS" if cond else "FAIL", name, extra))


user32 = ctypes.WinDLL("user32", use_last_error=True)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD)]


class _U(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP = 0x0080, 0x0100
XBUTTON1, XBUTTON2 = 1, 2


def send_mouse(down, up, xbtn=0, times=1, gap=0.05, hold=0.03):
    """模拟真实点击：按下后按住 hold 秒再抬起。

    GetAsyncKeyState 是 10ms 轮询，down+up 同一瞬间会漏（toggle 位被清零前没查到）。
    真人的鼠标点击也有几十毫秒的按住时间，所以这样才接近真实。
    """
    n = 0
    for _ in range(times):
        d = INPUT(type=0)
        d.u.mi = MOUSEINPUT(0, 0, xbtn, down, 0, 0)
        arr = (INPUT * 1)(d)
        n += user32.SendInput(1, ctypes.byref(arr), ctypes.sizeof(INPUT))
        time.sleep(hold)
        u = INPUT(type=0)
        u.u.mi = MOUSEINPUT(0, 0, xbtn, up, 0, 0)
        arr = (INPUT * 1)(u)
        n += user32.SendInput(1, ctypes.byref(arr), ctypes.sizeof(INPUT))
        time.sleep(gap)
    return n


db = os.path.join(BASE, "_mouse_test.db")
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass

root = tk.Tk()
st = K.Store(db)
app = K.StatsApp(root, cfg={"topmost": False, "compact": False, "repeat_ms": 0,
                            "pinned": [], "geometry": "1000x520",
                            "simulate": False, "mouse_on": True, "mouse_buttons": 5},
                 store=st, selftest=True)
root.update_idletasks()
root.update()
check("被动采集已启动", app.hook.ready.is_set() and app.hook.error == 0,
      "err=%s" % app.hook.error)
check("鼠标常开", app.hook.mouse_on)


def drain(seconds=1.2):
    end = time.time() + seconds
    while time.time() < end:
        root.update()
        time.sleep(0.04)


before = st.mouse_counts(None, None)
send_mouse(MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, times=4)
send_mouse(MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, times=3)
send_mouse(MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, times=2)
send_mouse(MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON1, times=2)
send_mouse(MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON2, times=1)
drain()
after = st.mouse_counts(None, None)


def delta(vk):
    return after.get(vk, 0) - before.get(vk, 0)


# GetAsyncKeyState 轮询 + 真人同时操作：计数允许偏差，但必须抓到大部分
def near(actual, expected, tol=2):
    return expected - 1 <= actual <= expected + tol


check("M1 左键计 4", near(delta(0x101), 4), "增量 %s" % delta(0x101))
check("M2 右键计 3", near(delta(0x102), 3), "增量 %s" % delta(0x102))
check("M3 中键计 2", near(delta(0x103), 2), "增量 %s" % delta(0x103))
check("M4 上侧键计 2", near(delta(0x104), 2), "增量 %s" % delta(0x104))
check("M5 下侧键计 1", near(delta(0x105), 1), "增量 %s" % delta(0x105))

# 键盘总数不应被鼠标污染
kbd = st.range_counts(None, None)
check("键盘计数不含鼠标", all(v not in kbd for v in K.MOUSE_ORDER), str(list(kbd)[:6]))

# 关掉鼠标后不再计数
app.hook.set_mouse(False, app.mouse_buttons)
b2 = st.mouse_counts(None, None)
send_mouse(MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, times=3)
drain(0.8)
a2 = st.mouse_counts(None, None)
inc = a2.get(0x101, 0) - b2.get(0x101, 0)
# 注入了 3 次；真人点窗口最多贡献 1~2 次，< 3 就说明钩子确实关了
check("钩子关闭后不再计鼠标", inc < 3, "增量 %s（注入 3 次）" % inc)
app.hook.set_mouse(True, app.mouse_buttons)

# 托盘与关闭隐藏
check("托盘创建成功", app.tray.ok, "hwnd=%s" % app.tray.hwnd)
app.hide_window()
root.update()
check("关闭按钮只隐藏", root.state() == "withdrawn", root.state())
app.show_window()
root.update()
check("唤回窗口", root.state() == "normal", root.state())

# 托盘右键菜单可构造（不真的弹出）
menu = app.dark_menu()
app.fill_settings_menu(menu)
labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
          if menu.type(i) != "separator"]
check("菜单含 CSV", any("CSV" in x for x in labels), str(labels))
check("菜单含退出", any("退出" in x for x in labels))
check("菜单含隐藏到托盘", any("托盘" in x for x in labels))

app.hook.stop()
app.tray.destroy()
st.close()
root.destroy()
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass

ok = all(r[1] for r in results)
print("MOUSE", "OK" if ok else "FAILED")
sys.exit(0 if ok else 1)


