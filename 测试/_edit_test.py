# -*- coding: utf-8 -*-
"""编辑模式：拖动位移、拖角缩放、双击复位、缩放比例联动。"""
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


db = os.path.join(BASE, "_edit.db")
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass

st = K.Store(db)
st.add_many(K.date.today().isoformat(), {0x41: 5, 0x20: 9})

root = tk.Tk()
root.geometry("1240x640")
app = K.StatsApp(root, cfg=dict(K.DEFAULT_CFG, topmost=False), store=st, selftest=True)
root.update_idletasks()
root.update()
app.show_page("主页")
root.update_idletasks()
root.update()

canvas = app.home_canvas
geom = app._layout_geom(canvas, with_mouse=False)
check("几何可用", geom is not None)
_pad, _gap, unit, rh, ox, oy = geom

# 关掉编辑模式时拖动不应改配置
rid = app.home_rects[0x41]
x0, y0, x1, y1 = canvas.bbox(rid)
cx, cy = int((x0 + x1) / 2), int((y0 + y1) / 2)
app.on_edit_press(Evt(canvas, cx, cy))
app.on_edit_motion(Evt(canvas, cx + 40, cy + 20))
app.on_edit_release(Evt(canvas, cx + 40, cy + 20))
check("非编辑模式不产生覆写", not app.key_overrides, str(app.key_overrides))

# 开启编辑模式，拖动位移
app.on_toggle_edit_mode()
root.update()
check("编辑模式开启", app.edit_mode)
rid = app.home_rects[0x41]
x0, y0, x1, y1 = canvas.bbox(rid)
cx, cy = int((x0 + x1) / 2), int((y0 + y1) / 2)
app.on_edit_press(Evt(canvas, cx, cy))
check("按下进入拖动状态", app._drag is not None and app._drag["mode"] == "move",
      str(app._drag and app._drag["mode"]))
app.on_edit_motion(Evt(canvas, cx + int(unit * 1.0), cy))
root.update()
ov = app.key_overrides.get(0x41)
check("横向拖动 1U", ov is not None and abs(ov["dx"] - 1.0) < 0.15,
      str(ov))
app.on_edit_release(Evt(canvas, cx, cy))
root.update()
check("松手后写入配置",
      app.cfg.get("key_overrides", {}).get(0x41) or
      app.cfg.get("key_overrides", {}).get("65"), str(app.cfg.get("key_overrides")))

# 拖右下角缩放（位移后重新取几何位置）
g_now = app._layout_geom(canvas, with_mouse=False)
_p2, _g2, u_now, rh_now, ox2, oy2 = g_now
rows_now = K.build_layout(app.key_overrides)
row_a = [r for r in rows_now if r[1] == 0x41][0]
hx1 = ox2 + (row_a[2] + row_a[4]) * u_now - _g2 * 0.5
hy1 = oy2 + (row_a[3] + row_a[5]) * (rh_now + _g2) - _g2 * 0.5
check("缩放热区可命中", app._hit_scale_handle(canvas, int(hx1) - 3, int(hy1) - 3) == 0x41,
      str(app._hit_scale_handle(canvas, int(hx1) - 3, int(hy1) - 3)))
app.on_edit_press(Evt(canvas, int(hx1) - 3, int(hy1) - 3))
check("右下角进入缩放", app._drag is not None and app._drag["mode"] == "size",
      str(app._drag and app._drag["mode"]))
base_dw = app.key_overrides[0x41]["dw"]
app.on_edit_motion(Evt(canvas, int(hx1) - 3 + int(u_now * 0.5), int(hy1) - 3))
root.update()
ov = app.key_overrides[0x41]
check("拖动加宽 0.5U", abs(ov["dw"] - (base_dw + 0.5)) < 0.2, str(ov))
app.on_edit_release(Evt(canvas, int(hx1), int(hy1)))
root.update()

# 宽度会影响实际布局
rows = K.build_layout(app.key_overrides)
row_a = [r for r in rows if r[1] == 0x41][0]
orig_a = [r for r in K.LAYOUT if r[1] == 0x41][0]
check("布局宽度已变", row_a[4] > orig_a[4], "%.2f vs %.2f" % (row_a[4], orig_a[4]))

# 双击复位单个键（用当前几何中心）
g_now = app._layout_geom(canvas, with_mouse=False)
_p3, _g3, u3, rh3, ox3, oy3 = g_now
row_a = [r for r in K.build_layout(app.key_overrides) if r[1] == 0x41][0]
ccx = int(ox3 + (row_a[2] + row_a[4] / 2.0) * u3)
ccy = int(oy3 + (row_a[3] + row_a[5] / 2.0) * (rh3 + _g3))
app.on_edit_double(Evt(canvas, ccx, ccy))
root.update()
check("双击复位该键", 0x41 not in app.key_overrides, str(app.key_overrides))

# 复位全部
app.key_overrides[0x42] = {"dx": 1.0, "dy": 0.0, "dw": 0.0}
app.key_overrides[0x43] = {"dx": 0.0, "dy": 1.0, "dw": 0.0}
app._save_overrides()
app.key_overrides = {}
app._save_overrides()
check("全部复位", not app.key_overrides and not app.cfg.get("key_overrides"))

# 缩放与键帽比例
app.change_ui_scale(-0.25)
root.update()
g2 = app._layout_geom(canvas, with_mouse=False)
check("缩放后仍正方形", g2 and abs(g2[2] - g2[3]) < 1e-6)
check("缩放变小", g2 and g2[2] < unit, "%.2f -> %.2f" % (unit, g2[2] if g2 else 0))
check("缩放已落盘", abs(app.cfg.get("ui_scale", 1) - app.ui_scale) < 1e-9)

app.on_toggle_edit_mode()
root.update()
check("编辑模式关闭", not app.edit_mode)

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
print("EDIT", "OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
