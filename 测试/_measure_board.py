# -*- coding: utf-8 -*-
"""测量画布上每个键帽的实际位置，检查配列是否与实拍图一致。"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import tkinter as tk

import key_stats as K

db = os.path.join(BASE, "_measure.db")
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass
st = K.Store(db)

root = tk.Tk()
root.geometry("1120x560")
app = K.StatsApp(root, cfg={"topmost": False, "compact": False, "repeat_ms": 0,
                            "pinned": [], "geometry": "1120x560"},
                 store=st, selftest=True)
root.update_idletasks()
root.update()
app.draw_board()
root.update()

c = app.canvas
cw = c.winfo_width()
print("canvas size:", cw, c.winfo_height())
print("%-8s %-6s %7s %7s %7s %7s" % ("label", "vk", "x0", "x1", "y0", "y1"))
rows = {}
for label, vk, x, y, w, h in K.LAYOUT:
    rid = app.rects[vk]
    x0, y0, x1, y1 = c.bbox(rid)
    rows.setdefault(y, []).append((x0, x1, y0, y1, label, w))

for y in sorted(rows):
    items = sorted(rows[y])
    covered = []
    for x0, x1, y0, y1, label, w in items:
        print("%-8s %-6d %7.1f %7.1f %7.1f %7.1f" % (label, 0, x0, x1, y0, y1))
    # 检查同一行内是否重叠
    prev_end = None
    for x0, x1, y0, y1, label, w in items:
        if prev_end is not None and x0 < prev_end - 1:
            print("  !! 重叠: %s 与上一个键 (x0=%.1f < %.1f)" % (label, x0, prev_end))
        prev_end = x1
    print("  --- 行 %d: %d 个键, 最右 %.1f / 画布宽 %d" % (y, len(items), prev_end, cw))
    print()

app.hook.stop()
st.close()
root.destroy()
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass
