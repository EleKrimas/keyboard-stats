# -*- coding: utf-8 -*-
"""编辑模式拖动鼠标：位移、拖角改大小、双击复位；以及窗口尺寸固定。"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import tkinter as tk

import key_stats as K

results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print("%s %s %s" % ("PASS" if cond else "FAIL", name, extra))


class Evt(object):
    def __init__(self, widget, x, y):
        self.widget = widget
        self.x = x
        self.y = y
        self.x_root = x
        self.y_root = y


db = os.path.join(BASE, "_mouse_edit.db")
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass

st = K.Store(db)
st.add_many(K.date.today().isoformat(), {0x41: 5, 0x101: 77, 0x102: 33})

root = tk.Tk()
app = K.StatsApp(root, cfg=dict(K.DEFAULT_CFG, topmost=False), store=st, selftest=True)
root.update_idletasks()
root.update()
app.show_page("主页")
root.update_idletasks()
root.update()

canvas = app.home_canvas
geom = app._layout_geom(canvas, with_mouse=True)
check("几何可用", geom is not None)
_pad, _gap, unit, rh, ox, oy = geom

# 窗口尺寸固定
check("窗口不可拉伸", root.resizable() == (False, False), str(root.resizable()))
check("窗口 min=max", root.minsize() == root.maxsize(),
      "%s vs %s" % (root.minsize(), root.maxsize()))

# 非编辑模式拖鼠标不应有变化
rect0 = app._mouse_rect(geom)
cxx = int((rect0[0] + rect0[2]) / 2)
cyy = int((rect0[1] + rect0[3]) / 2)
app.on_edit_press(Evt(canvas, cxx, cyy))
app.on_edit_motion(Evt(canvas, cxx + 80, cyy + 40))
app.on_edit_release(Evt(canvas, cxx + 80, cyy + 40))
BASE_OFF = dict(K.DEFAULT_CFG["mouse_offset"])
check("非编辑模式鼠标不动", app.mouse_offset == BASE_OFF, str(app.mouse_offset))

app.on_toggle_edit_mode()
root.update()
geom = app._layout_geom(canvas, with_mouse=True)
rect0 = app._mouse_rect(geom)
cxx = int((rect0[0] + rect0[2]) / 2)
cyy = int((rect0[1] + rect0[3]) / 2)

# 拖动鼠标（移动）
app.on_edit_press(Evt(canvas, cxx, cyy))
check("点中鼠标进入 mmove", app._drag is not None and app._drag["mode"] == "mmove",
      str(app._drag and app._drag["mode"]))
app.on_edit_motion(Evt(canvas, cxx + int(unit * 2), cyy + int(rh * 1)))
root.update()
check("鼠标横向位移 2U",
      abs(app.mouse_offset["dx"] - (BASE_OFF["dx"] + 2.0)) < 0.25, str(app.mouse_offset))
check("鼠标纵向位移 1 行",
      abs(app.mouse_offset["dy"] - (BASE_OFF["dy"] + 1.0)) < 0.25, str(app.mouse_offset))
app.on_edit_release(Evt(canvas, cxx, cyy))
check("鼠标位移已存盘", "mouse_offset" in app.cfg and
      abs(app.cfg["mouse_offset"]["dx"] - app.mouse_offset["dx"]) < 1e-6,
      str(app.cfg.get("mouse_offset")))

# 拖右下角改大小
geom = app._layout_geom(canvas, with_mouse=True)
rect1 = app._mouse_rect(geom)
mx1, my1 = rect1[2], rect1[3]
app.on_edit_press(Evt(canvas, int(mx1) - 4, int(my1) - 4))
check("点右下角进入 msize", app._drag is not None and app._drag["mode"] == "msize",
      str(app._drag and app._drag["mode"]))
before_w = rect1[2] - rect1[0]
before_h = rect1[3] - rect1[1]
app.on_edit_motion(Evt(canvas, int(mx1) - 4 + int(unit * 0.4), int(my1) - 4))
root.update()
rect2 = app._mouse_rect(app._layout_geom(canvas, with_mouse=True))
check("鼠标变宽", (rect2[2] - rect2[0]) > before_w,
      "%.1f -> %.1f" % (before_w, rect2[2] - rect2[0]))
check("高度同比跟着变（体型不变）",
      abs(((rect2[3] - rect2[1]) / (rect2[2] - rect2[0]))
          - ((before_h) / before_w)) < 0.03,
      "%.3f vs %.3f" % ((rect2[3] - rect2[1]) / (rect2[2] - rect2[0]),
                        before_h / before_w))
app.on_edit_release(Evt(canvas, int(mx1), int(my1)))

# 双击鼠标复位
geom = app._layout_geom(canvas, with_mouse=True)
rect3 = app._mouse_rect(geom)
app.on_edit_double(Evt(canvas, int((rect3[0] + rect3[2]) / 2),
                       int((rect3[1] + rect3[3]) / 2)))
root.update()
check("双击鼠标复位", app.mouse_offset == BASE_OFF, str(app.mouse_offset))

# 缩放时窗口尺寸同步
w0 = root.winfo_width()
app.change_ui_scale(0.1)
root.update_idletasks()
root.update()
w1 = root.winfo_width()
check("缩放后窗口变宽", w1 > w0, "%d -> %d" % (w0, w1))
check("缩放后窗口仍锁死", root.resizable() == (False, False))

app.on_toggle_edit_mode()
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
print("MOUSEEDIT", "OK" if ok else "FAILED")
sys.exit(0 if ok else 1)

