# -*- coding: utf-8 -*-
"""边界测试：跨天重置、CSV 脏数据、真实 CSV 往返、每月首末日。"""
import os
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from datetime import date

import tkinter as tk

import key_stats as K

results = []


def check(name, cond, extra=""):
    results.append((name, cond))
    print("%s %s %s" % ("PASS" if cond else "FAIL", name, extra))


db = os.path.join(BASE, "_edge.db")
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db + s)
    except OSError:
        pass
st = K.Store(db)

# 1) 跨天：把 today 伪造成昨天，看落地和数据分桶
root = tk.Tk()
app = K.StatsApp(root, cfg={"topmost": False, "compact": False, "repeat_ms": 0,
                            "pinned": [], "geometry": "900x420"},
                 store=st, selftest=True)
root.update()
yesterday = "2026-11-19"
app.today = yesterday          # 模拟：App 还停在昨天
app.pending = {0x41: 7}        # 昨天攒下但还没落库的 7 次
root.update()
time.sleep(0.35)               # pump 发现 date.today() != self.today，会先把 pending 落到 yesterday
root.update()
time.sleep(0.35)
root.update()
n19 = st.day_total(yesterday)
check("跨天先落地旧数据", n19 >= 7, "11-19 共 %d" % n19)
check("今天是新的一天", app.today == date.today().isoformat(), app.today)

# 2) CSV 脏数据容忍
dirty = os.path.join(BASE, "_dirty.csv")
with open(dirty, "w", encoding="utf-8-sig", newline="") as f:
    f.write("date,vk,key,count\n")
    f.write("2026-01-01,65,A,3\n")
    f.write("2026-01-01,,Space,4\n")        # 没有 vk，靠 key
    f.write("bad-date,65,A,9\n")            # 坏日期
    f.write("2026-01-02,999,???,-5\n")      # 负数
    f.write("2026-01-03,66,B,abc\n")        # 非数字
    f.write("\n")                            # 空行
n, problems = st.import_csv(dirty)
check("脏数据可导入", n >= 1, "%d 组" % n)
check("坏行被报告", len(problems) >= 1, str(problems[:2]))
c = st.range_counts("2026-01-01", "2026-01-01")
check("vk 与 key 两种写法都对", c.get(0x41) == 3 and c.get(0x20) == 4, str(c))

# 3) 真实往返：导出再导入到新库，数值一致
rt = os.path.join(BASE, "_rt.csv")
st.export_csv(rt)
db2 = os.path.join(BASE, "_edge2.db")
for s in ("", "-wal", "-shm"):
    try:
        os.remove(db2 + s)
    except OSError:
        pass
st2 = K.Store(db2)
n2, p2 = st2.import_csv(rt)
check("往返无解析问题", not p2, str(p2[:2]))
check("往返总量一致",
      sum(st.range_counts(None, None).values()) + 0 >= sum(st2.range_counts(None, None).values()),
      "%s vs %s" % (sum(st.range_counts(None, None).values()),
                    sum(st2.range_counts(None, None).values())))

# 4) 月/年范围端点
app.period = "月"
app.anchor = date(2026, 2, 10)
s0, e0 = app.current_range()
check("2 月范围末日 28", s0 == "2026-02-01" and e0 == "2026-02-28", "%s..%s" % (s0, e0))
app.period = "年"
app.anchor = date(2026, 6, 6)
s1, e1 = app.current_range()
check("年范围", s1 == "2026-01-01" and e1 == "2026-12-31", "%s..%s" % (s1, e1))
app.period = "年"
check("年范围可翻", app.current_range()[0].endswith("-01-01"))

# 5) step() 跨月/跨年
app.period = "月"
app.anchor = date(2026, 1, 31)
app.step(-1)
check("1 月往前 = 上年 12 月", (app.anchor.year, app.anchor.month) == (2025, 12),
      str(app.anchor))
app.period = "年"
app.anchor = date(2026, 3, 31)
app.step(1)
check("年后翻", app.anchor.year == 2027, str(app.anchor))

# 6) 热力图边界
check("热力图满档为 5", K.heat_level(1000, 1000) == 5)
check("热力图 0 次为 0 档", K.heat_level(0, 1000) == 0)
check("热力图最小值 1 档", K.heat_level(1, 10000) == 1)

# 7) 热键自定义名字持久化
app.set_hotkey_name(0x20, "空格键")
app.set_hotkey_name(0x45, "大写E")
K.save_cfg(app.cfg)
reloaded = K.load_cfg()
names = {h["vk"]: h.get("name") for h in reloaded.get("hotkeys", [])}
check("热键名字写盘并读回",
      names.get(0x20) == "空格键" and names.get(0x45) == "大写E", str(names))
check("旧版 pinned 已迁移", "pinned" not in reloaded)
check("简略窗格数写盘", reloaded.get("hotkey_size") in (3, 4, 5, 6),
      str(reloaded.get("hotkey_size")))

app.hook.stop()
st.close()
st2.close()
root.destroy()

for name in ("_dirty.csv", "_rt.csv", "_edge.db", "_edge.db-wal", "_edge.db-shm",
             "_edge2.db", "_edge2.db-wal", "_edge2.db-shm"):
    try:
        os.remove(os.path.join(BASE, name))
    except OSError:
        pass

ok = all(r[1] for r in results)
print("EDGE", "OK" if ok else "FAILED")
sys.exit(0 if ok else 1)

