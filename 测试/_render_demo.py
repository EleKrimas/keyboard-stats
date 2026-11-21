# -*- coding: utf-8 -*-
"""渲染：主页 100% / 编辑模式（鼠标被拖动）/ 缩放 80% / 简略窗。"""
import ctypes
import os
import sys
from ctypes import wintypes

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import random
import tkinter as tk
from datetime import date

from PIL import Image

import key_stats as K

u = ctypes.windll.user32
gdi = ctypes.windll.gdi32
u.GetParent.restype = ctypes.c_void_p
u.GetParent.argtypes = (ctypes.c_void_p,)


class BMI(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


def grab_hwnd(hwnd, path):
    r = wintypes.RECT()
    u.GetWindowRect.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.RECT))
    u.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r))
    w, h = max(1, r.right - r.left), max(1, r.bottom - r.top)
    hdc = u.GetWindowDC(ctypes.c_void_p(hwnd))
    mdc = gdi.CreateCompatibleDC(hdc)
    bmp = gdi.CreateCompatibleBitmap(hdc, w, h)
    gdi.SelectObject(mdc, bmp)
    if not u.PrintWindow(ctypes.c_void_p(hwnd), mdc, 2):
        u.PrintWindow(ctypes.c_void_p(hwnd), mdc, 0)
    bmi = BMI(ctypes.sizeof(BMI), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
    Image.frombuffer("RGBA", (w, h), buf.raw, "raw", "BGRA", 0, 1).convert("RGB").save(path)
    gdi.DeleteObject(bmp)
    gdi.DeleteDC(mdc)
    u.ReleaseDC(ctypes.c_void_p(hwnd), hdc)
    print("saved", path, (w, h))


def top_hwnd(widget):
    return u.GetParent(ctypes.c_void_p(widget.winfo_id()))


db = os.path.join(BASE, "_demo.db")
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass

st = K.Store(db)
rnd = random.Random(11)
today = date.today().isoformat()
for lab, vk in K.KEYS:
    w = rnd.choice([0, 0, 0, 4, 15, 40, 90, 200, 520])
    if w:
        st.add_many(today, {vk: w})
st.add_many(today, {0x20: 1480, 0x45: 960, 0x41: 640,
                    0x101: 1020, 0x102: 310, 0x103: 90, 0x104: 120, 0x105: 45})

root = tk.Tk()
app = K.StatsApp(root, cfg={"topmost": True, "compact": False, "repeat_ms": 0,
                            "hotkeys": [], "hotkey_size": 3, "geometry": "",
                            "mouse_buttons": 5, "data_dir": "", "auto_migrate": True,
                            "ui_scale": 1.0, "key_overrides": {},
                            "mouse_offset": {"dx": 0.0, "dy": 0.0, "dw": 0.0}},
                 store=st, selftest=True)
root.update()
app.refresh(force=True)
app.show_page("主页")
root.update()


def phase1():
    root.update()
    grab_hwnd(top_hwnd(root), os.path.join(BASE, "_shot_home.png"))
    # 编辑模式 + 鼠标拖到右侧、放大
    app.on_toggle_edit_mode()
    app.mouse_offset = {"dx": 2.4, "dy": 0.6, "dw": 0.5}
    app.key_overrides[0x41] = {"dx": 0.0, "dy": -0.3, "dw": 0.0}
    app._edit_vk = K.MOUSE_OBJ
    app.redraw_boards()
    root.after(500, phase2)


def phase2():
    root.update()
    grab_hwnd(top_hwnd(root), os.path.join(BASE, "_shot_edit.png"))
    app.on_toggle_edit_mode()
    app.reset_mouse_offset()
    app.key_overrides = {}
    app._save_overrides()
    app.change_ui_scale(-0.2)
    root.after(600, phase3)


def phase3():
    root.update()
    grab_hwnd(top_hwnd(root), os.path.join(BASE, "_shot_scale.png"))
    app.reset_ui_scale()
    app.show_page("统计")
    root.after(600, phase4)


def phase4():
    root.update()
    grab_hwnd(top_hwnd(root), os.path.join(BASE, "_shot_stats.png"))
    app.show_page("主页")
    for vk in (0x45, 0x20, 0x41):
        app.recent.appendleft(vk)
    app.enter_compact()
    root.after(600, phase5)


def phase5():
    app.compact_win.update()
    grab_hwnd(top_hwnd(app.compact_win), os.path.join(BASE, "_shot_compact.png"))
    app.exit_compact()
    root.after(250, phase6)


def phase6():
    app.hook.stop()
    app.tray.destroy()
    st.close()
    root.destroy()


root.after(1500, phase1)
root.mainloop()
print("done")
