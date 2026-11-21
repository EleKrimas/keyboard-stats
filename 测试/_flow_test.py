# -*- coding: utf-8 -*-
"""模拟用户流程：启动 -> 关闭窗口(应隐藏) -> 再从托盘唤回 -> 退出。"""
import os
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import tkinter as tk

import key_stats as K

db = os.path.join(BASE, "_flow.db")
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass

st = K.Store(db)
root = tk.Tk()
app = K.StatsApp(root, cfg=dict(K.DEFAULT_CFG, simulate=False, mouse_on=False),
                 store=st, selftest=True)
root.update_idletasks()
root.update()

print("1. 启动后窗口状态:", root.state(), "托盘:", bool(app.tray.ok))

app.hide_window()
root.update()
print("2. 点关闭后:", root.state(), "(应 withdrawn)")

app.show_window()
root.update()
print("3. 托盘唤回后:", root.state(), "(应 normal)")

# 简略模式 + 隐藏
app.enter_compact()
root.update()
print("4. 简略模式:", app.compact_win is not None)
app.hide_window()
root.update()
print("5. 简略模式下关闭:", root.state(), app.compact_win.state())
app.show_window()
root.update()
print("6. 唤回:", app.compact_win.state())
app.exit_compact()
root.update()

app.hook.stop()
app.tray.destroy()
st.close()
root.destroy()
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass
print("done")
