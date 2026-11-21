# -*- coding: utf-8 -*-
"""数据文件夹：迁移、切换、路径持久化。"""
import os
import shutil
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

import tkinter as tk

import key_stats as K

results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print("%s %s %s" % ("PASS" if cond else "FAIL", name, extra))


src_dir = os.path.join(BASE, "_dataA")
dst_dir = os.path.join(BASE, "_dataB")
for d in (src_dir, dst_dir):
    shutil.rmtree(d, ignore_errors=True)
os.makedirs(src_dir, exist_ok=True)

cfg = dict(K.DEFAULT_CFG)
cfg["data_dir"] = src_dir
cfg["topmost"] = False
db = os.path.join(src_dir, "key_stats.db")
st = K.Store(db)
st.add_many("2026-11-20", {0x41: 42})
total_before = sum(st.range_counts(None, None).values())
check("源库有数据", total_before == 42, str(total_before))

root = tk.Tk()
app = K.StatsApp(root, cfg=cfg, store=st, selftest=True)
root.update_idletasks()
root.update()
check("启动用配置里的数据目录", os.path.dirname(app._db_path()) == src_dir, app._db_path())

# 迁移到新目录
ok, msg = app._migrate_to(dst_dir)
root.update()
check("迁移成功", ok, msg)
app.cfg["data_dir"] = dst_dir
K.save_cfg(app.cfg)
app.store.close()
app.store = K.Store(K.db_path_for(app.cfg))
after = sum(app.store.range_counts(None, None).values())
check("迁移后数据完整", after == total_before, "%s -> %s" % (total_before, after))
check("新库在新目录", os.path.dirname(app._db_path()) == dst_dir, app._db_path())
check("源文件仍在", os.path.exists(db))

# 写新数据，确认落到新库
app.store.add_many("2026-11-21", {0x42: 3})
check("新数据写进新库",
      app.store.range_counts("2026-11-21", "2026-11-21").get(0x42) == 3)

# 配置持久化
reloaded = K.load_cfg()
check("数据目录写盘", reloaded.get("data_dir") == dst_dir, reloaded.get("data_dir"))

# 迁移函数本身
ok2, msg2 = K.migrate_data(dst_dir, dst_dir)
check("同路径迁移幂等", ok2, msg2)

app.hook.stop()
app.tray.destroy()
app.store.close()
root.destroy()
shutil.rmtree(src_dir, ignore_errors=True)
shutil.rmtree(dst_dir, ignore_errors=True)

ok_all = all(r[1] for r in results)
print("DATA", "OK" if ok_all else "FAILED")
sys.exit(0 if ok_all else 1)
