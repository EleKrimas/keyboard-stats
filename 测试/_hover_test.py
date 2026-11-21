# -*- coding: utf-8 -*-
"""悬停显示数据 + 右键自定义热键名字。"""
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


db = os.path.join(BASE, "_hover.db")
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass

st = K.Store(db)
st.add_many(K.date.today().isoformat(), {0x41: 11, 0x20: 7, 0x45: 3})

root = tk.Tk()
root.geometry("1240x640")
app = K.StatsApp(root, cfg=dict(K.DEFAULT_CFG, topmost=False), store=st, selftest=True)
root.update_idletasks()
root.update()
app.show_page("主页")
root.update_idletasks()
root.update()

# 找到 A 键的中心坐标，模拟鼠标移上去
canvas = app.home_canvas
rid = app.home_rects.get(0x41)
check("A 键已绘制", rid is not None)
x0, y0, x1, y1 = canvas.bbox(rid)
cx, cy = int((x0 + x1) / 2), int((y0 + y1) / 2)


class E(object):
    pass


evt = E()
evt.widget = canvas
evt.x, evt.y = cx, cy
app.on_hover(evt)
root.update()
text = app.home_detail.cget("text")
check("悬停显示该键数据", "今日 11" in text, text)

# 悬停到别的键应切换
rid2 = app.home_rects.get(0x20)
bx0, by0, bx1, by1 = canvas.bbox(rid2)
evt2 = E()
evt2.widget = canvas
evt2.x, evt2.y = int((bx0 + bx1) / 2), int((by0 + by1) / 2)
app.on_hover(evt2)
root.update()
text2 = app.home_detail.cget("text")
check("换键后数据跟着变", "Space" in text2 and "今日 7" in text2, text2)

# 离开画布清空
app._hover_clear()
root.update()
check("移开后提示恢复", "鼠标移到键帽" in app.home_detail.cget("text"))

# 右键自定义名字
app.set_hotkey_name(0x41, "攻击键")
check("自定义名字生效", app.hotkey_label(0x41) == "攻击键", app.hotkey_label(0x41))
check("未命名的用键名", app.hotkey_label(0x45) == "E", app.hotkey_label(0x45))

# 悬停时显示自定义名
app.on_hover(evt)
root.update()
text3 = app.home_detail.cget("text")
check("悬停显示自定义名", "攻击键" in text3, text3)

# 恢复默认
app.clear_hotkey_name(0x41)
check("恢复默认键名", app.hotkey_label(0x41) == "A", app.hotkey_label(0x41))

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
print("HOVER", "OK" if ok else "FAILED")
sys.exit(0 if ok else 1)
