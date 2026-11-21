# -*- coding: utf-8 -*-
"""真实按键捕获测试：后台起 App，用 SendInput 打键，检查数据库计数。"""
import ctypes
import os
import sys
import time
from ctypes import wintypes

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import tkinter as tk

import key_stats as K

db = os.path.join(BASE, "_capture.db")
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass

KEYEVENTF_KEYUP = 0x0002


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


user32 = ctypes.WinDLL("user32", use_last_error=True)


def send_vk(vk, times=1, hold_repeat=0, gap=0.03):
    """每次按下之间留 gap 秒。

    GetAsyncKeyState 是 10ms 轮询，瞬间连发会被合并成一次（真实手指做不到）。
    所以要按真人的节奏注入，每次按下之间至少间隔一个轮询周期。
    """
    for _ in range(times):
        seq = []
        for _r in range(1 + hold_repeat):
            inp = INPUT(type=1)
            inp.u.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
            seq.append(inp)
        inp = INPUT(type=1)
        inp.u.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
        seq.append(inp)
        arr = (INPUT * len(seq))(*seq)
        user32.SendInput(len(seq), ctypes.byref(arr), ctypes.sizeof(INPUT))
        if gap:
            time.sleep(gap)


results = []


def check(name, cond, extra=""):
    results.append((name, cond, extra))
    print("%s %s %s" % ("PASS" if cond else "FAIL", name, extra))


root = tk.Tk()
st = K.Store(db)
app = K.StatsApp(root, cfg={"topmost": False, "compact": False, "repeat_ms": 0,
                            "pinned": [], "geometry": "900x420"},
                 store=st, selftest=True)
root.update()
check("被动采集已启动", app.hook.ready.is_set() and app.hook.error == 0,
      "err=%s" % app.hook.error)

# 1) 普通单次按键（用增量断言，避免真人按键干扰）
start_counts = st.range_counts(None, None)
for _ in range(5):
    send_vk(0x41)          # A
send_vk(0x20, times=3)     # Space 三次
root.update()
time.sleep(0.9)
for _ in range(30):
    root.update()
    time.sleep(0.05)

counts = st.range_counts(None, None)


def delta(vk):
    return counts.get(vk, 0) - start_counts.get(vk, 0)


def near(actual, expected, tol=2):
    # 真人可能同时在敲键盘：允许多记几次，但不能少记
    return expected <= actual <= expected + tol


check("A 计 5 次", near(delta(0x41), 5), "增量 %s" % delta(0x41))
check("Space 计 3 次", near(delta(0x20), 3), "增量 %s" % delta(0x20))

# 2) 长按自动重复（keydown 重复无 keyup）应只算 1 次
before = st.range_counts(None, None).get(0x42, 0)
send_vk(0x42, times=1, hold_repeat=8)   # B 一串重复 keydown
root.update()
time.sleep(0.9)
for _ in range(30):
    root.update()
    time.sleep(0.05)
after = st.range_counts(None, None).get(0x42, 0)
check("长按去重只算 1 次", after - before == 1, "增量 %d" % (after - before))

# 3) 界面上的视图数字应当跟着动
app.set_period("日")
for _ in range(30):
    root.update()
    time.sleep(0.05)
check("日视图包含 A", app.view_counts.get(0x41, 0) >= 5, "view=%s" % app.view_counts.get(0x41))
check("最近记录上限 6", len(app.recent) <= K.HOTKEY_MAX, "%d" % len(app.recent))
app.show_page("统计")
root.update_idletasks()
root.update()
app.draw_board()
root.update()
check("画布已绘制", len(app.rects) == 99, "%d" % len(app.rects))

# 4) 右键菜单能造出来（不真的弹出）
menu = app.dark_menu()
app.fill_settings_menu(menu)
labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)
          if menu.type(i) != "separator"]
check("设置菜单项完整",
      any("CSV" in x for x in labels) and any("设置" in x for x in labels), str(labels))

# 5) 右键不再固定热键（该能力已移除）
check("右键不再固定热键", not hasattr(app, "toggle_pin"))
menu_stat = app.dark_menu()
menu_stat.add_command(label="A", state="disabled")
check("按键右键菜单可构造", menu_stat.index("end") >= 0)


def chip_texts():
    out = []
    for chip in app.chips:
        parts = []
        for item in chip.find_all():
            if chip.type(item) == "text":
                parts.append(chip.itemcget(item, "text"))
        out.append("".join(parts))
    return out


# 6) 简略模式同步最近 5 键（不含次数）
app.recent.clear()
for vk in (0x20, 0x41, 0x42):   # 从旧到新，最新的在最左
    app.recent.appendleft(vk)
app.enter_compact()
root.update()
time.sleep(0.2)
root.update()
app.update_compact()
texts = chip_texts()
check("简略窗格数跟随设置", len(app.chips) == app.hotkey_size, str(texts))
check("简略窗含最近按过的键", {"B", "A"} <= set(texts), str(texts))
check("简略窗只显示键名", all(len(t) <= 6 and not t.isdigit() for t in texts), str(texts))
check("简略窗无多余格子", len(texts) == app.hotkey_size, "%d" % len(texts))
check("简略窗齿轮按钮", app.gear_button is not None)
check("简略窗置顶按钮", app.pin_button is not None)
app.exit_compact()
root.update()

app.hook.stop()
st.close()
root.destroy()

for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass

ok = all(r[1] for r in results)
print("CAPTURE", "OK" if ok else "FAILED")
sys.exit(0 if ok else 1)







