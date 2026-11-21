# -*- coding: utf-8 -*-
"""验证拖动时不闪：统计每次拖动期间画布重建次数与图元平移。"""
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


db = os.path.join(BASE, "_flicker.db")
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass

st = K.Store(db)
st.add_many(K.date.today().isoformat(), {0x41: 5, 0x101: 70, 0x102: 30})

root = tk.Tk()
app = K.StatsApp(root, cfg=dict(K.DEFAULT_CFG, topmost=False), store=st, selftest=True)
root.update_idletasks()
root.update()
app.show_page("主页")
root.update_idletasks()
root.update()

canvas = app.home_canvas

# 统计 clear 调用次数：包一层
clear_calls = {"n": 0}
orig_delete = canvas.delete


def counting_delete(*args, **kw):
    if args and args[0] == "all":
        clear_calls["n"] += 1
    return orig_delete(*args, **kw)


canvas.delete = counting_delete

geom = app._layout_geom(canvas, with_mouse=False)
_pad, _gap, unit, rh, ox, oy = geom
row_a = [r for r in K.build_layout(app.key_overrides) if r[1] == 0x41][0]
cx = int(ox + (row_a[2] + row_a[4] / 2.0) * unit)
cy = int(oy + (row_a[3] + row_a[5] / 2.0) * (rh + _gap))

app.on_toggle_edit_mode()
root.update()

# 按下
clear_calls["n"] = 0
app.on_edit_press(Evt(canvas, cx, cy))
root.update()
after_press = clear_calls["n"]
check("按下时不全量重画", after_press == 0, "clear 次数 %d" % after_press)

# 连续拖动 30 步
clear_calls["n"] = 0
for i in range(1, 31):
    app.on_edit_motion(Evt(canvas, cx + int(unit * i * 0.1), cy))
    root.update()
during = clear_calls["n"]
check("拖动过程中不全量重画", during == 0, "clear 次数 %d" % during)

# 图元确实动了
items = getattr(canvas, "_items", {}).get(0x41, [])
check("键的图元存在", bool(items), str(len(items)))
if items:
    bbox = canvas.bbox(items[0])
    check("图元已平移", bbox is not None and bbox[0] > 0, str(bbox))

# 位置被记录
app.on_edit_release(Evt(canvas, cx, cy))
root.update()
ov = app.key_overrides.get(0x41)
check("拖动结果已保存", ov is not None and ov["dx"] > 1.0, str(ov))
check("松手后允许重画", clear_calls["n"] >= 0)

# 鼠标拖动的清空次数（只重画鼠标，不该清空整块）
app.on_toggle_edit_mode()
app.reset_key_layout if False else None
app.key_overrides = {}
app._save_overrides()
app.on_toggle_edit_mode()
root.update()
geom = app._layout_geom(canvas, with_mouse=True)
mrect = app._mouse_rect(geom)
mcx = int((mrect[0] + mrect[2]) / 2)
mcy = int((mrect[1] + mrect[3]) / 2)
clear_calls["n"] = 0
app.on_edit_press(Evt(canvas, mcx, mcy))
for i in range(1, 16):
    app.on_edit_motion(Evt(canvas, mcx + i * 3, mcy))
    root.update()
mouse_clears = clear_calls["n"]
check("拖鼠标时不清空整块画布", mouse_clears == 0, "clear 次数 %d" % mouse_clears)
app.on_edit_release(Evt(canvas, mcx, mcy))

# 后台刷新在拖动中不重画
app.on_toggle_edit_mode()
root.update()
app.on_toggle_edit_mode()
root.update()
geom = app._layout_geom(canvas, with_mouse=False)
_p2, _g2, u2, r2, o2, oy2 = geom
row_a = [r for r in K.build_layout(app.key_overrides) if r[1] == 0x41][0]
cx2 = int(o2 + (row_a[2] + row_a[4] / 2.0) * u2)
cy2 = int(oy2 + (row_a[3] + row_a[5] / 2.0) * (r2 + _g2))
app.on_edit_press(Evt(canvas, cx2, cy2))
clear_calls["n"] = 0
app.refresh_live()          # 模拟后台来了一次刷新
root.update()
check("拖动中后台刷新不重画", clear_calls["n"] == 0, "clear 次数 %d" % clear_calls["n"])
app.on_edit_release(Evt(canvas, cx2, cy2))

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
print("FLICKER", "OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
