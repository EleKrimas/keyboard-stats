# -*- coding: utf-8 -*-
"""
按键统计 · Key Stats  (Windows / Python 3.8+ / 仅标准库)

隐私原则：只统计**每个键/每个鼠标键被按下的次数**。
不记录按键内容、输入顺序、窗口标题、剪贴板或任何文本数据。

用法：
    python key_stats.py            # 启动
    pythonw key_stats.py           # 启动（无控制台）
    python key_stats.py --selftest # 自检
"""

import calendar
import csv
import ctypes
import json
import math
import os
import queue
import sqlite3
import sys
import threading
import tkinter as tk
from collections import deque
from ctypes import wintypes
from datetime import date, datetime, timedelta
from tkinter import filedialog

APP_NAME = "按键统计"
TRAY_CLASS = "KeyStatsTrayWnd"
TRAY_MSG = 0x8001          # WM_APP 区间，用于托盘回调
TRAY_UID = 1
MENU_SHOW, MENU_QUIT = 1001, 1002


# ---------------------------------------------------------------- 路径 / 配置

def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


BASE_DIR = app_dir()
# 所有生成的文件（库、配置、导出、日志）默认都收进这个文件夹，exe 旁边只留一个 exe
DATA_FOLDER = "keyboard"
DATA_ROOT = os.path.join(BASE_DIR, DATA_FOLDER)

LEGACY_NAMES = ("key_stats.db", "key_stats.db-wal", "key_stats.db-shm",
                "settings.json", "start.log", "crash.log")

DB_FILENAME = "key_stats.db"
CFG_FILENAME = "settings.json"


def ensure_data_root():
    """确保 keyboard 文件夹存在；首次运行时把散在 exe 旁边的文件挪进去。"""
    try:
        os.makedirs(DATA_ROOT, exist_ok=True)
    except OSError:
        return BASE_DIR
    moved = False
    for name in LEGACY_NAMES:
        src = os.path.join(BASE_DIR, name)
        dst = os.path.join(DATA_ROOT, name)
        if not os.path.exists(src):
            continue
        if os.path.exists(dst):
            continue          # 目标已有，别覆盖用户数据
        try:
            os.replace(src, dst)
            moved = True
        except OSError:
            try:
                import shutil
                shutil.move(src, dst)
                moved = True
            except Exception:
                pass
    return DATA_ROOT


CFG_PATH = os.path.join(ensure_data_root(), CFG_FILENAME)


def default_db_dir():
    return ensure_data_root()

DEFAULT_CFG = {
    "topmost": True,
    "compact": False,
    "repeat_ms": 0,
    "hotkeys": [],           # 自定义热键：[{"vk": 32, "name": "空格"}]
    "hotkey_size": 3,        # 简略模式显示几个键（3~6）
    "geometry": "",
    "mouse_buttons": 5,      # 3 = 三键，5 = 带双侧键
    "data_dir": "",          # 数据文件夹（空 = 程序同目录）
    "auto_migrate": True,    # 改文件夹时自动迁移数据
    "ui_scale": 1.0,         # 整体缩放比例（键盘 + 鼠标 + 字体一起等比缩）
    "key_overrides": {},     # 编辑模式改过的键位
    # 内置基准：编辑模式调好后的鼠标位置/大小，首次运行就按这个来
    "mouse_offset": {"dx": 0.437, "dy": -0.646, "dw": -0.304},
}

HOTKEY_MIN, HOTKEY_MAX = 3, 6
UI_SCALE_MIN, UI_SCALE_MAX = 0.6, 1.8
UI_SCALE_STEP = 0.05


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    try:
        with open(CFG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k in DEFAULT_CFG:
                if k in data:
                    cfg[k] = data[k]
    except (OSError, ValueError):
        pass
    # 兼容旧版 pinned（整型 vk 列表）
    if isinstance(cfg.get("pinned"), list) and not cfg.get("hotkeys"):
        cfg["hotkeys"] = [{"vk": int(v), "name": ""} for v in cfg["pinned"]
                          if isinstance(v, int)]
    cfg.pop("pinned", None)
    cfg["hotkeys"] = [h for h in (cfg.get("hotkeys") or [])
                      if isinstance(h, dict) and isinstance(h.get("vk"), int)]
    try:
        cfg["hotkey_size"] = max(HOTKEY_MIN, min(HOTKEY_MAX, int(cfg.get("hotkey_size", 3))))
    except (TypeError, ValueError):
        cfg["hotkey_size"] = 3
    if cfg.get("mouse_buttons") not in (3, 5):
        cfg["mouse_buttons"] = 5
    if not isinstance(cfg.get("data_dir"), str):
        cfg["data_dir"] = ""
    try:
        s = float(cfg.get("ui_scale", 1.0))
    except (TypeError, ValueError):
        s = 1.0
    cfg["ui_scale"] = max(UI_SCALE_MIN, min(UI_SCALE_MAX, round(s, 3)))
    cfg["key_overrides"] = clean_overrides(cfg.get("key_overrides"))
    cfg["mouse_offset"] = clean_mouse_offset(cfg.get("mouse_offset"))
    return cfg


def save_cfg(cfg):
    try:
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def resolve_data_dir(cfg):
    """数据文件夹：配置里有就用它，否则用 keyboard 文件夹。"""
    d = (cfg or {}).get("data_dir") or default_db_dir()
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        d = default_db_dir()
    return d


def db_path_for(cfg):
    return os.path.join(resolve_data_dir(cfg), DB_FILENAME)


def migrate_data(src_dir, dst_dir):
    """把 src 下的库文件搬到 dst。返回 (是否成功, 说明)。"""
    import shutil
    try:
        if os.path.abspath(src_dir) == os.path.abspath(dst_dir):
            return True, "路径相同，无需迁移"
        os.makedirs(dst_dir, exist_ok=True)
        moved = 0
        for suffix in ("key_stats.db", "key_stats.db-wal", "key_stats.db-shm"):
            src = os.path.join(src_dir, suffix)
            if not os.path.exists(src):
                continue
            shutil.copy2(src, os.path.join(dst_dir, suffix))
            moved += 1
        return True, ("已迁移 %d 个文件到\n%s" % (moved, dst_dir)) if moved \
            else "源文件夹里没有数据文件"
    except Exception as exc:
        return False, "迁移失败：%s" % exc


# ---------------------------------------------------------------- 暗色主题

BG = "#0c0e12"
PANEL = "#141821"
PANEL_2 = "#1a1f29"
BORDER = "#252c39"
BORDER_SOFT = "#1f2531"
TEXT = "#e8ecf4"
TEXT_DIM = "#8b95a7"
TEXT_MUTE = "#5b6473"
ACCENT = "#8b7cf6"
ACCENT_SOFT = "#2a2545"
MINT = "#6db8c8"

HEAT_FILL = ["#171c25", "#4b2a17", "#7d3b16", "#b5551a", "#e8842c", "#ffc266"]
HEAT_TEXT = ["#4e5766", "#e8cdb8", "#f7e0cc", "#fff2e4", "#2c1708", "#3b2005"]

FONT_UI = "Microsoft YaHei UI"
FONT_MONO = "Consolas"


def heat_level(n, best):
    if n <= 0 or best <= 0:
        return 0
    t = (float(n) / float(best)) ** 0.5
    return max(1, min(5, 1 + int(t * 4.999)))


def rounded_pts(x0, y0, x1, y1, r, steps=4):
    r = max(0.0, min(r, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    pts = []
    corners = ((x1 - r, y0 + r, -90.0), (x1 - r, y1 - r, 0.0),
               (x0 + r, y1 - r, 90.0), (x0 + r, y0 + r, 180.0))
    for cx, cy, a0 in corners:
        for i in range(steps + 1):
            a = math.radians(a0 + 90.0 * i / steps)
            pts.extend((cx + r * math.cos(a), cy + r * math.sin(a)))
    return pts


# ---------------------------------------------------------------- 配列
# 主键区 0~16U ｜ 导航/方向 16~19U ｜ 小键盘 19~22U
# 相对上一版：RShift 与右区收窄、方向键下沉嵌入、Home/End/PgUp/PgDn/Del 移到小键盘上方

VK_NUMPAD_ENTER = 0x10D
LLKHF_EXTENDED = 0x01
TOTAL_U = 22.0

# 鼠标
MOUSE_VKS = {0x101: "M1", 0x102: "M2", 0x104: "M4", 0x105: "M5", 0x103: "M3"}
MOUSE_ORDER = [0x101, 0x102, 0x103, 0x104, 0x105]
MOUSE_OBJ = "mouse"      # 编辑模式里代表“鼠标图形”这个可拖动对象的标识

_L = []


def _k(label, vk, x, y, w=1.0, h=1):
    _L.append((label, vk, float(x), int(y), float(w), int(h)))


# --- 行 0：Esc + F1~F12 + 导航五键（Home/End/PgUp/PgDn/Del 放在小键盘上方）
_k("Esc", 0x1B, 0, 0)
for _i in range(1, 13):
    _k("F%d" % _i, 0x6F + _i, _i, 0)
_k("Home", 0x24, 17, 0)
_k("End", 0x23, 18, 0)
_k("PgUp", 0x21, 19, 0)
_k("PgDn", 0x22, 20, 0)
_k("Del", 0x2E, 21, 0)

# --- 行 1：数字行 + 小键盘 Lock / * / -
_k("`", 0xC0, 0, 1)
for _i, _ch in enumerate("1234567890"):
    _k(_ch, ord(_ch), 1 + _i, 1)
_k("-", 0xBD, 11, 1)
_k("=", 0xBB, 12, 1)
_k("Back", 0x08, 13, 1, 2)
_k("Lock", 0x91, 18, 1)
_k("/", 0x6F, 19, 1)
_k("*", 0x6A, 20, 1)
_k("KP-", 0x6D, 21, 1)

# --- 行 2：Tab 行 + 小键盘 7 8 9 与长加号
_k("Tab", 0x09, 0, 2, 1.5)
for _i, _ch in enumerate("QWERTYUIOP"):
    _k(_ch, ord(_ch), 1.5 + _i, 2)
_k("[", 0xDB, 11.5, 2)
_k("]", 0xDD, 12.5, 2)
_k("\\", 0xDC, 13.5, 2, 1.5)
_k("7", 0x67, 18, 2)
_k("8", 0x68, 19, 2)
_k("9", 0x69, 20, 2)
_k("+", 0x6B, 21, 2, 1, 2)

# --- 行 3：Caps 行 + 小键盘 4 5 6
_k("Caps", 0x14, 0, 3, 1.75)
for _i, _ch in enumerate("ASDFGHJKL"):
    _k(_ch, ord(_ch), 1.75 + _i, 3)
_k(";", 0xBA, 10.75, 3)
_k("'", 0xDE, 11.75, 3)
_k("Enter", 0x0D, 12.75, 3, 2.25)
_k("4", 0x64, 18, 3)
_k("5", 0x65, 19, 3)
_k("6", 0x66, 20, 3)

# --- 行 4：Shift 行（RShift 缩到 1.75U）+ ↑ + 小键盘 1 2 3
_k("LShift", 0xA0, 0, 4, 2.25)
for _i, _ch in enumerate("ZXCVBNM"):
    _k(_ch, ord(_ch), 2.25 + _i, 4)
_k(",", 0xBC, 9.25, 4)
_k(".", 0xBE, 10.25, 4)
_k("/", 0xBF, 11.25, 4)
_k("RShift", 0xA1, 12.25, 4, 1.75)
_k("↑", 0x26, 15.54, 4)
_k("1", 0x61, 18, 4)
_k("2", 0x62, 19, 4)
_k("3", 0x63, 20, 4)
# 小键盘回车：上下拉长跨 行4~5，右沿与「+」对齐，和 3 / . 齐平
_k("NEnter", VK_NUMPAD_ENTER, 21, 4, 1, 2)

# --- 行 5：底行 + ← ↓ → + 小键盘 0 / .（0 缩到 1.5U，方向键正好嵌在空隙里）
_k("LCtrl", 0xA2, 0, 5, 1.25)
_k("Win", 0x5B, 1.25, 5, 1.25)
_k("LAlt", 0xA4, 2.5, 5, 1.25)
_k("Space", 0x20, 3.75, 5, 6.75)
_k("RAlt", 0xA5, 10.5, 5, 1.25)
_k("Fn", 0xFF, 11.75, 5, 1.0)
_k("RCtrl", 0xA3, 12.75, 5, 1.25)
_k("←", 0x25, 14.54, 5)
_k("↓", 0x28, 15.54, 5)
_k("→", 0x27, 16.54, 5)
_k("0", 0x60, 18, 5, 2)
_k(".", 0x6E, 20, 5, 1.0)
LAYOUT = _L
KEYS = [(row[0], row[1]) for row in LAYOUT]
KEY_BY_VK = {vk: label for (label, vk) in KEYS}
VK_BY_LABEL = {label: vk for (label, vk) in KEYS}

assert len(LAYOUT) == len({row[1] for row in LAYOUT}), "存在重复 VK"
for _row in LAYOUT:
    assert _row[2] + _row[4] <= TOTAL_U + 1e-9, "越界: %s" % (_row[0],)

# 编辑模式可以改这些：{vk: {"dx": 位移, "dy": 位移, "dw": 宽度增减}}
# 键高固定为 1 行：缩放只按行高推算，保证长宽同比、不变形。
MIN_W, MAX_W = 0.4, 4.0
MIN_DX, MAX_DX = -4.0, 4.0
MIN_DY, MAX_DY = -3.0, 3.0


def clean_overrides(raw):
    """把配置里的覆写洗成安全值。"""
    out = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        try:
            vk = int(k)
        except (TypeError, ValueError):
            continue
        if not isinstance(v, dict):
            continue
        try:
            dx = float(v.get("dx", 0))
            dy = float(v.get("dy", 0))
            dw = float(v.get("dw", 0))
        except (TypeError, ValueError):
            continue
        dx = max(MIN_DX, min(MAX_DX, dx))
        dy = max(MIN_DY, min(MAX_DY, dy))
        dw = max(MIN_W - 1.0, min(MAX_W - 1.0, dw))
        if abs(dx) < 1e-9 and abs(dy) < 1e-9 and abs(dw) < 1e-9:
            continue
        out[vk] = {"dx": round(dx, 3), "dy": round(dy, 3), "dw": round(dw, 3)}
    return out


def build_layout(overrides=None):
    """按覆写生成实际绘制用的键位：[(label, vk, x, y, w, h)]。"""
    ov = overrides or {}
    rows = []
    for label, vk, x, y, w, h in LAYOUT:
        o = ov.get(vk)
        if o:
            x = x + o.get("dx", 0.0)
            y = y + o.get("dy", 0.0)
            w = max(MIN_W, min(MAX_W, w + o.get("dw", 0.0)))
        rows.append((label, vk, x, y, w, h))
    return rows


def clean_mouse_offset(raw):
    """鼠标位置/大小的覆写，安全值。dx/dy 单位是 U，dw 是宽度增减（U）。"""
    base = {"dx": 0.0, "dy": 0.0, "dw": 0.0}
    if not isinstance(raw, dict):
        return base
    try:
        base["dx"] = max(-6.0, min(6.0, float(raw.get("dx", 0))))
        base["dy"] = max(-4.0, min(4.0, float(raw.get("dy", 0))))
        base["dw"] = max(-0.5, min(2.0, float(raw.get("dw", 0))))
    except (TypeError, ValueError):
        return {"dx": 0.0, "dy": 0.0, "dw": 0.0}
    return {k: round(v, 3) for k, v in base.items()}


def layout_extent(rows):
    """实际用到的总宽（U），用来做等比缩放时的容器计算。"""
    mx = 0.0
    for label, vk, x, y, w, h in rows:
        mx = max(mx, x + w)
    return max(mx, TOTAL_U)


def key_name(vk):
    if vk in MOUSE_VKS:
        return MOUSE_VKS[vk]
    return KEY_BY_VK.get(vk, "0x%02X" % vk)


def is_mouse(vk):
    return vk in MOUSE_VKS


# ---------------------------------------------------------------- 数据层

class Store(object):
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS press ("
            " day TEXT NOT NULL,"
            " vk INTEGER NOT NULL,"
            " n INTEGER NOT NULL DEFAULT 0,"
            " PRIMARY KEY (day, vk))")
        self.conn.execute("CREATE INDEX IF NOT EXISTS idx_day ON press(day)")
        self.conn.commit()

    def add_many(self, day, counts):
        rows = [(day, int(vk), int(n)) for vk, n in counts.items() if n]
        if not rows:
            return
        with self.lock:
            self.conn.executemany(
                "INSERT INTO press(day, vk, n) VALUES(?,?,?) "
                "ON CONFLICT(day, vk) DO UPDATE SET n = n + excluded.n", rows)
            self.conn.commit()

    def range_counts(self, start=None, end=None, exclude_mouse=True):
        sql = "SELECT vk, SUM(n) FROM press"
        args = []
        where = []
        if start is not None:
            where.append("day BETWEEN ? AND ?")
            args.extend((start, end))
        if exclude_mouse:
            for vk in MOUSE_VKS:
                where.append("vk <> ?")
                args.append(vk)
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " GROUP BY vk"
        with self.lock:
            cur = self.conn.execute(sql, args)
            return {int(vk): int(n) for vk, n in cur.fetchall() if n}

    def mouse_counts(self, start=None, end=None):
        sql = "SELECT vk, SUM(n) FROM press WHERE vk IN (%s)" % ",".join(
            str(v) for v in MOUSE_ORDER)
        args = []
        if start is not None:
            sql += " AND day BETWEEN ? AND ?"
            args.extend((start, end))
        sql += " GROUP BY vk"
        with self.lock:
            cur = self.conn.execute(sql, args)
            return {int(vk): int(n) for vk, n in cur.fetchall() if n}

    def bucket_counts(self, vk):
        t = date.today()
        d = t.isoformat()
        m0 = t.replace(day=1).isoformat()
        m1 = t.replace(day=calendar.monthrange(t.year, t.month)[1]).isoformat()
        y0 = t.replace(month=1, day=1).isoformat()
        y1 = t.replace(month=12, day=31).isoformat()
        with self.lock:
            row = self.conn.execute(
                "SELECT"
                " SUM(CASE WHEN day = ? THEN n ELSE 0 END),"
                " SUM(CASE WHEN day BETWEEN ? AND ? THEN n ELSE 0 END),"
                " SUM(CASE WHEN day BETWEEN ? AND ? THEN n ELSE 0 END),"
                " SUM(n) FROM press WHERE vk = ?",
                (d, m0, m1, y0, y1, int(vk))).fetchone()
        return [int(x or 0) for x in row]

    def day_total(self, day, exclude_mouse=True):
        sql = "SELECT SUM(n) FROM press WHERE day = ?"
        if exclude_mouse:
            sql += " AND vk NOT IN (%s)" % ",".join(str(v) for v in MOUSE_ORDER)
        with self.lock:
            row = self.conn.execute(sql, (day,)).fetchone()
        return int((row[0] if row else 0) or 0)

    def active_days(self):
        with self.lock:
            row = self.conn.execute(
                "SELECT COUNT(*) FROM (SELECT day FROM press GROUP BY day)").fetchone()
        return int((row[0] if row else 0) or 0)

    def daily_totals(self, start, end):
        sql = ("SELECT day, SUM(n) FROM press WHERE day BETWEEN ? AND ? "
               "AND vk NOT IN (%s) GROUP BY day" % ",".join(str(v) for v in MOUSE_ORDER))
        with self.lock:
            cur = self.conn.execute(sql, (start, end))
            return {str(d): int(n) for d, n in cur.fetchall()}

    def reset_day(self, day):
        with self.lock:
            self.conn.execute("DELETE FROM press WHERE day = ?", (day,))
            self.conn.commit()

    def reset_all(self):
        with self.lock:
            self.conn.execute("DELETE FROM press")
            self.conn.commit()

    def export_csv(self, path):
        with self.lock:
            rows = self.conn.execute("SELECT day, vk, n FROM press ORDER BY day, vk").fetchall()
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["date", "vk", "key", "count"])
            for day, vk, n in rows:
                w.writerow([day, int(vk), key_name(int(vk)), int(n)])
        return len(rows)

    def import_csv(self, path):
        agg = {}
        problems = []
        with open(path, "r", newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames:
                raise ValueError("空 CSV")
            for lineno, raw in enumerate(reader, start=2):
                row = {str(k).strip().lower(): (v or "") for k, v in raw.items() if k}
                try:
                    day = (row.get("date") or row.get("day") or "").strip()
                    datetime.strptime(day, "%Y-%m-%d")
                    n = int(float((row.get("count") or row.get("n") or "0").strip() or 0))
                    if n <= 0:
                        continue
                    vk_s = (row.get("vk") or "").strip()
                    if vk_s:
                        vk = int(vk_s)
                    else:
                        label = (row.get("key") or "").strip()
                        vk = MOUSE_VKS_BY_NAME.get(label) or VK_BY_LABEL.get(label)
                    if vk is None:
                        raise ValueError("缺少 vk/key")
                    agg[(day, int(vk))] = agg.get((day, int(vk)), 0) + n
                except Exception as exc:
                    if len(problems) < 5:
                        problems.append("第 %d 行: %s" % (lineno, exc))
        if agg:
            rows = [(d, vk, n) for (d, vk), n in agg.items()]
            with self.lock:
                self.conn.executemany(
                    "INSERT INTO press(day, vk, n) VALUES(?,?,?) "
                    "ON CONFLICT(day, vk) DO UPDATE SET n = n + excluded.n", rows)
                self.conn.commit()
        return len(agg), problems

    def close(self):
        try:
            with self.lock:
                self.conn.commit()
                self.conn.close()
        except Exception:
            pass


MOUSE_VKS_BY_NAME = {v: k for k, v in MOUSE_VKS.items()}


# ---------------------------------------------------------------- 全局钩子

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
WM_QUIT = 0x0012
WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN = 0x0201, 0x0204, 0x0207
WM_XBUTTONDOWN = 0x020B
XBUTTON1, XBUTTON2 = 0x0001, 0x0002


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class InputHook(threading.Thread):
    """WH_KEYBOARD_LL + WH_MOUSE_LL：跨应用生效，只看 VK / 鼠标按键，不碰内容与坐标。"""

    def __init__(self, out_queue, repeat_ms=0, mouse_on=True, mouse_buttons=5):
        threading.Thread.__init__(self, name="input-hook", daemon=True)
        self.q = out_queue
        self.repeat_ms = int(repeat_ms)
        self.mouse_on = bool(mouse_on)
        self.mouse_buttons = 3 if mouse_buttons not in (3, 5) else int(mouse_buttons)
        self.ready = threading.Event()
        self.error = 0
        self.stopping = False
        self.tid = 0
        self.kb_hook = None
        self.ms_hook = None
        self._down = set()
        self._last = {}
        self.user32 = None
        self._kb_ref = HOOKPROC(self._on_key)
        self._ms_ref = HOOKPROC(self._on_mouse)

    def _emit(self, vk, t):
        if self.repeat_ms <= 0 or t - self._last.get(vk, -100000) >= self.repeat_ms:
            self._last[vk] = t
            try:
                self.q.put_nowait(vk)
            except Exception:
                pass

    def _on_key(self, n_code, w_param, l_param):
        try:
            if n_code == 0:
                kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = int(kb.vkCode)
                if vk == 0x0D and (int(kb.flags) & LLKHF_EXTENDED):
                    vk = VK_NUMPAD_ENTER
                if w_param in (WM_KEYUP, WM_SYSKEYUP):
                    self._down.discard(vk)
                elif w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                    if vk not in self._down:
                        self._down.add(vk)
                        self._emit(vk, int(kb.time))
        except Exception:
            pass
        return self.user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _on_mouse(self, n_code, w_param, l_param):
        try:
            if n_code == 0 and self.mouse_on:
                vk = None
                if w_param == WM_LBUTTONDOWN:
                    vk = 0x101
                elif w_param == WM_RBUTTONDOWN:
                    vk = 0x102
                elif w_param == WM_MBUTTONDOWN:
                    vk = 0x103
                elif w_param == WM_XBUTTONDOWN and self.mouse_buttons == 5:
                    ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    xb = (int(ms.mouseData) >> 16) & 0xFFFF
                    if xb == XBUTTON1:
                        vk = 0x104
                    elif xb == XBUTTON2:
                        vk = 0x105
                if vk is not None:
                    ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    self._emit(vk, int(ms.time))
        except Exception:
            pass
        return self.user32.CallNextHookEx(None, n_code, w_param, l_param)

    def set_mouse(self, on, buttons):
        self.mouse_on = bool(on)
        self.mouse_buttons = 3 if buttons not in (3, 5) else int(buttons)

    def run(self):
        try:
            self.user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            u = self.user32
            u.SetWindowsHookExW.restype = ctypes.c_void_p
            u.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, ctypes.c_void_p, wintypes.DWORD)
            u.CallNextHookEx.restype = LRESULT
            u.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int,
                                         wintypes.WPARAM, wintypes.LPARAM)
            u.UnhookWindowsHookEx.restype = wintypes.BOOL
            u.UnhookWindowsHookEx.argtypes = (ctypes.c_void_p,)
            u.GetMessageW.restype = ctypes.c_int
            u.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), ctypes.c_void_p,
                                      wintypes.UINT, wintypes.UINT)
            u.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
            u.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
            u.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT,
                                             wintypes.WPARAM, wintypes.LPARAM)

            self.tid = int(kernel32.GetCurrentThreadId())
            kernel32.GetModuleHandleW.restype = ctypes.c_void_p
            kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
            hmod = kernel32.GetModuleHandleW(None)

            self.kb_hook = u.SetWindowsHookExW(WH_KEYBOARD_LL, self._kb_ref, hmod, 0)
            if not self.kb_hook:
                self.error = ctypes.get_last_error()
                self.ready.set()
                return
            self.ms_hook = u.SetWindowsHookExW(WH_MOUSE_LL, self._ms_ref, hmod, 0)
            self.ready.set()

            msg = wintypes.MSG()
            while not self.stopping:
                r = u.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if r == 0 or r == -1:
                    break
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self.error = getattr(exc, "winerror", 0) or 1
            self.ready.set()
        finally:
            try:
                if self.user32:
                    for h in (self.kb_hook, self.ms_hook):
                        if h:
                            self.user32.UnhookWindowsHookEx(h)
                self.kb_hook = self.ms_hook = None
            except Exception:
                pass

    def stop(self):
        self.stopping = True
        try:
            if self.tid and self.user32:
                self.user32.PostThreadMessageW(self.tid, WM_QUIT, 0, 0)
        except Exception:
            pass


# ---------------------------------------------------------------- 托盘

class Tray(object):
    """任务栏托盘图标：关闭窗口后进程留在这里。"""

    def __init__(self, on_show, on_quit):
        self.ok = False
        self.hwnd = None
        self.hicon = None
        self._proc = None
        self.on_show = on_show
        self.on_quit = on_quit
        try:
            u = ctypes.windll.user32
            k = ctypes.windll.kernel32
            u.CreateWindowExW.restype = ctypes.c_void_p
            u.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                          wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                          ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
            u.RegisterClassW.restype = wintypes.ATOM

            WNDPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_void_p, ctypes.c_uint,
                                         ctypes.c_size_t, ctypes.c_ssize_t)
            u.DefWindowProcW.restype = LRESULT
            u.DefWindowProcW.argtypes = (ctypes.c_void_p, ctypes.c_uint,
                                         ctypes.c_size_t, ctypes.c_ssize_t)

            def wndproc(h, msg, wp, lp):
                if msg == TRAY_MSG:
                    low = int(lp) & 0xFFFF
                    if low in (0x0202, 0x0205):      # WM_LBUTTONUP / WM_RBUTTONUP
                        if low == 0x0205:
                            self.popup_menu()
                        else:
                            self.on_show()
                if msg == 0x0010:                     # WM_CLOSE
                    self.remove()
                return u.DefWindowProcW(h, msg, wp, lp)

            self._proc = WNDPROC(wndproc)

            class WNDCLASS(ctypes.Structure):
                _fields_ = [("style", ctypes.c_uint), ("lpfnWndProc", WNDPROC),
                            ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                            ("hInstance", ctypes.c_void_p), ("hIcon", ctypes.c_void_p),
                            ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
                            ("lpszMenuName", ctypes.c_wchar_p),
                            ("lpszClassName", ctypes.c_wchar_p)]

            wc = WNDCLASS()
            wc.lpfnWndProc = self._proc
            wc.hInstance = k.GetModuleHandleW(None)
            wc.lpszClassName = TRAY_CLASS
            self._atom = u.RegisterClassW(ctypes.byref(wc))
            err = k.GetLastError()
            if not self._atom and err not in (1410, 0):   # 1410 = 类已存在
                return
            u.CreateWindowExW.restype = ctypes.c_void_p
            self.hwnd = u.CreateWindowExW(0, TRAY_CLASS, APP_NAME, 0, 0, 0, 0, 0,
                                          None, None, wc.hInstance, None)
            if not self.hwnd:
                return
            self.ok = True
        except Exception:
            self.ok = False

    def _nid(self, tip="按键统计"):
        class NOTIFYICONDATA(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", ctypes.c_void_p),
                        ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                        ("uCallbackMessage", wintypes.UINT), ("hIcon", ctypes.c_void_p),
                        ("szTip", wintypes.WCHAR * 128)]
        nid = NOTIFYICONDATA()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATA)
        nid.hWnd = self.hwnd
        nid.uID = TRAY_UID
        nid.uFlags = 0x1 | 0x2 | 0x4
        nid.uCallbackMessage = TRAY_MSG
        nid.hIcon = self.hicon or ctypes.windll.user32.LoadIconW(None, ctypes.c_void_p(32512))
        nid.szTip = tip
        return nid

    def add(self, tip="按键统计"):
        if not self.ok:
            return False
        try:
            nid = self._nid(tip)
            return bool(ctypes.windll.shell32.Shell_NotifyIconW(0, ctypes.byref(nid)))
        except Exception:
            return False

    def set_icon(self, hicon):
        if hicon:
            self.hicon = hicon

    def remove(self):
        if not self.ok:
            return
        try:
            nid = self._nid()
            ctypes.windll.shell32.Shell_NotifyIconW(2, ctypes.byref(nid))
        except Exception:
            pass

    def popup_menu(self):
        try:
            u = ctypes.windll.user32
            menu = u.CreatePopupMenu()
            u.AppendMenuW(menu, 0, MENU_SHOW, "显示窗口")
            u.AppendMenuW(menu, 0x800, 0, None)
            u.AppendMenuW(menu, 0, MENU_QUIT, "退出")
            pt = wintypes.POINT()
            u.GetCursorPos(ctypes.byref(pt))
            u.SetForegroundWindow(ctypes.c_void_p(self.hwnd))
            cmd = u.TrackPopupMenu(menu, 0x0100, pt.x, pt.y, 0,  # TPM_RETURNCMD
                                   ctypes.c_void_p(self.hwnd), None)
            u.DestroyMenu(menu)
            if cmd == MENU_SHOW:
                self.on_show()
            elif cmd == MENU_QUIT:
                self.on_quit()
        except Exception:
            pass

    def destroy(self):
        self.remove()
        try:
            if self.hwnd:
                ctypes.windll.user32.DestroyWindow(ctypes.c_void_p(self.hwnd))
        except Exception:
            pass


# ---------------------------------------------------------------- 自绘控件

class Pill(tk.Canvas):
    def __init__(self, master, text, command=None, width=None, height=30,
                 radius=15, active=False, kind="ghost", font=None, bg=None):
        self._bg = bg or master.cget("bg")
        tk.Canvas.__init__(self, master, width=width or 8, height=height,
                           bg=self._bg, highlightthickness=0, bd=0)
        self.command = command
        self.radius = radius
        self.height = height
        self.kind = kind
        self.active = active
        self.font = font or (FONT_UI, 9)
        self.text = text
        self._fixed_width = width
        self._hover = False
        self._enabled = True
        self._measure()
        self._redraw()
        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.configure(cursor="hand2")

    def _measure(self):
        if self._fixed_width:
            self.configure(width=self._fixed_width)
            return
        tmp = self.create_text(-9999, -9999, text=self.text, font=self.font, anchor="nw")
        x0, _y0, x1, _y1 = self.bbox(tmp)
        self.delete(tmp)
        self.configure(width=max((x1 - x0) + 28, 40))

    def _colors(self):
        if not self._enabled:
            return PANEL, TEXT_MUTE, BORDER_SOFT
        if self.kind == "accent":
            if self.active:
                return ACCENT, "#ffffff", ACCENT
            return (PANEL_2 if self._hover else PANEL), TEXT, ACCENT if self._hover else BORDER
        if self.active:
            return ACCENT, "#0c0e12", ACCENT
        if self._hover:
            return PANEL_2, TEXT, BORDER
        return PANEL, TEXT_DIM, BORDER_SOFT

    def _redraw(self):
        self.delete("all")
        w = int(self.cget("width"))
        h = self.height
        fill, fg, outline = self._colors()
        self.create_polygon(rounded_pts(1, 1, w - 1, h - 1, self.radius),
                            fill=fill, outline=outline, width=1)
        self.create_text(w / 2.0, h / 2.0 + 0.5, text=self.text,
                         font=self.font, fill=fg, anchor="center")

    def set_text(self, text, active=None):
        self.text = text
        if active is not None:
            self.active = active
        self._measure()
        self._redraw()

    def set_active(self, active):
        if self.active != active:
            self.active = active
            self._redraw()

    def set_enabled(self, enabled):
        if self._enabled != enabled:
            self._enabled = enabled
            self.configure(cursor="hand2" if enabled else "arrow")
            self._redraw()

    def _on_click(self, _evt):
        if self._enabled and self.command:
            self.command()

    def _on_enter(self, _evt):
        self._hover = True
        self._redraw()

    def _on_leave(self, _evt):
        self._hover = False
        self._redraw()


class IconButton(tk.Canvas):
    def __init__(self, master, draw, command=None, size=30, bg=None):
        self._bg = bg or master.cget("bg")
        tk.Canvas.__init__(self, master, width=size, height=size, bg=self._bg,
                           highlightthickness=0, bd=0)
        self.size = size
        self.draw = draw
        self.command = command
        self._hover = False
        self._redraw()
        self.bind("<Button-1>", self._on_click)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.configure(cursor="hand2")

    def _redraw(self):
        self.delete("all")
        s = self.size
        fill = PANEL_2 if self._hover else PANEL
        outline = ACCENT if self._hover else BORDER_SOFT
        self.create_polygon(rounded_pts(1, 1, s - 1, s - 1, 9),
                            fill=fill, outline=outline, width=1)
        self.draw(self, s / 2.0, s / 2.0, s, ACCENT if self._hover else TEXT_DIM)

    def _on_click(self, _evt):
        if self.command:
            self.command()

    def _on_enter(self, _evt):
        self._hover = True
        self._redraw()

    def _on_leave(self, _evt):
        self._hover = False
        self._redraw()


def draw_gear(c, cx, cy, size, color):
    r_out, r_mid, r_in = size * 0.28, size * 0.21, size * 0.085
    pts = []
    teeth = 8
    for i in range(teeth * 2):
        ang = (math.pi / teeth) * i - math.pi / 2
        r = r_out if i % 2 == 0 else r_mid
        pts.extend((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    c.create_polygon(pts, fill=color, outline=color, width=1)
    c.create_oval(cx - r_in, cy - r_in, cx + r_in, cy + r_in,
                  fill=c.cget("bg"), outline=c.cget("bg"))


def draw_pin(c, cx, cy, size, color, pinned=False):
    """置顶图钉。
    关闭：整个图钉斜着（转 45°），空心。
    开启：尖头朝下的实心图钉。"""
    s = size * 0.30
    if pinned:
        # 实心：帽 + 尖头向下
        head = [(cx - s * 0.85, cy - s * 0.95),
                (cx + s * 0.85, cy - s * 0.95),
                (cx + s * 0.62, cy - s * 0.20),
                (cx - s * 0.62, cy - s * 0.20)]
        c.create_polygon(head, fill=color, outline=color, width=1)
        c.create_polygon([(cx - s * 0.62, cy - s * 0.20),
                          (cx + s * 0.62, cy - s * 0.20),
                          (cx, cy + s * 1.15)],
                         fill=color, outline=color, width=1)
    else:
        # 空心 + 斜 45°：用细的针身和空心帽
        pts = [(cx - s * 0.78, cy - s * 0.28),
               (cx - s * 0.28, cy - s * 0.78),
               (cx + s * 0.16, cy - s * 0.34),
               (cx - s * 0.34, cy + s * 0.16)]
        c.create_polygon(pts, fill="", outline=color, width=2)
        c.create_line(cx - s * 0.34, cy + s * 0.16, cx + s * 0.62, cy + s * 1.02,
                      fill=color, width=2)


def draw_mode_swap(c, cx, cy, size, color, compact=False):
    """普通 / 简略 模式切换：两个互相反向的方框 + 箭头。"""
    s = size * 0.26
    a = PANEL if compact else PANEL_2
    # 左上小框（键盘）与右下小框（小窗）
    c.create_rectangle(cx - s * 1.15, cy - s * 0.95, cx - s * 0.05, cy + s * 0.05,
                       outline=color, width=2, fill="")
    c.create_rectangle(cx + s * 0.05, cy + s * 0.05, cx + s * 1.15, cy + s * 0.95,
                       outline=color, width=2, fill="")
    # 中间的换向箭头
    c.create_line(cx - s * 0.10, cy + s * 0.72, cx + s * 0.58, cy + s * 0.72,
                  fill=color, width=2, arrow="last", arrowshape=(5, 6, 3))
    c.create_line(cx + s * 0.10, cy - s * 0.72, cx - s * 0.58, cy - s * 0.72,
                  fill=color, width=2, arrow="last", arrowshape=(5, 6, 3))


def draw_whale(c, cx, cy, size, color):
    w = size * 0.30
    h = size * 0.20
    bg = c.cget("bg")
    c.create_oval(cx - w, cy - h * 0.8, cx + w * 0.8, cy + h, fill=color, outline=color)
    c.create_polygon(cx - w * 0.25, cy + h * 0.5, cx + w * 0.35, cy + h * 0.55,
                     cx + w * 0.02, cy + h * 1.55, fill=color, outline=color)
    c.create_polygon(cx + w * 0.62, cy - h * 0.05, cx + w * 1.42, cy - h * 1.05,
                     cx + w * 1.30, cy + h * 0.10, cx + w * 0.66, cy + h * 0.42,
                     fill=color, outline=color)
    er = max(1.2, size * 0.030)
    ex, ey = cx - w * 0.50, cy - h * 0.22
    c.create_oval(ex - er, ey - er, ex + er, ey + er, fill=bg, outline=bg)
    sq = size * 0.10
    c.create_arc(cx - w * 0.75, cy - h * 2.4, cx - w * 0.75 + sq * 2, cy - h * 2.4 + sq * 1.6,
                 start=300, extent=120, style="arc", outline=color, width=2)


def draw_mouse(c, x0, y0, x1, y1, counts, best, buttons=5):
    """参考图形状的鼠标：上圆下圆的胶囊轮廓，上半左右两键 + 中央小滚轮，下半掌托。
    鼠标上不用热力图，直接正常显示次数：
    左键 M1 / 右键 M2 各自显示次数；M3 只画滚轮形状不标字；
    侧键（M4+M5）合计成一个数字显示在中下部；没有侧键数就不显示。"""
    w = x1 - x0
    h = y1 - y0
    if w < 8 or h < 12:
        return
    cx = (x0 + x1) / 2.0
    r_top = w / 2.0                 # 顶部半圆半径
    split = y0 + h * 0.42           # 左右键与掌托的分界

    # ---- 外壳：上圆 + 中段 + 下圆，一次画成整体
    outline = BORDER
    c.create_oval(x0, y0, x1, y0 + w, fill=PANEL_2, outline=outline, width=1)
    c.create_oval(x0, y1 - w, x1, y1, fill=PANEL_2, outline=outline, width=1)
    c.create_rectangle(x0, y0 + r_top, x1, y1 - r_top, fill=PANEL_2, outline="")
    c.create_line(x0, y0 + r_top, x0, y1 - r_top, fill=outline)
    c.create_line(x1, y0 + r_top, x1, y1 - r_top, fill=outline)
    c.create_arc(x0 + 1, y0 + 1, x1 - 1, y0 + w - 1, start=0, extent=180,
                 style="arc", outline=outline)
    c.create_arc(x0 + 1, y1 - w + 1, x1 - 1, y1 - 1, start=180, extent=180,
                 style="arc", outline=outline)

    # ---- 上半：左右键只分界，不画方框
    gap_w = max(3.0, w * 0.10)      # 中间滚轮槽宽度
    inset_x = w * 0.085             # 左右内缩
    key_top = y0 + r_top * 0.42
    key_bot = split - h * 0.012
    if key_bot - key_top < 6:
        key_top = y0 + r_top * 0.30
        key_bot = split - 1

    lx0, lx1 = x0 + inset_x, cx - gap_w / 2
    rx0, rx1 = cx + gap_w / 2, x1 - inset_x
    # 只用一条分界线区隔左右键，键面上不放框
    c.create_line(cx, y0 + r_top * 0.55, cx, split, fill=BORDER)

    # ---- 数字：正常显示次数，不加框
    n_left = counts.get(0x101, 0)
    n_right = counts.get(0x102, 0)
    ty = (key_top + key_bot) / 2.0
    num_font = (FONT_MONO, 7, "bold") if w < 70 else (FONT_MONO, 8, "bold")

    def put_num(n, ax0, ax1):
        c.create_text((ax0 + ax1) / 2.0, ty, text=str(n),
                      fill=(TEXT if n else TEXT_MUTE), font=num_font)

    put_num(n_left, lx0, lx1)
    put_num(n_right, rx0, rx1)

    # ---- 中央滚轮（M3）：细长空心胶囊，不标字
    wheel_w = max(3.0, gap_w * 0.62)
    wheel_top = key_top + (key_bot - key_top) * 0.18
    wheel_bot = key_bot - (key_bot - key_top) * 0.18
    c.create_polygon(rounded_pts(cx - wheel_w / 2, wheel_top,
                                 cx + wheel_w / 2, wheel_bot, wheel_w / 2),
                     fill=PANEL_2, outline=TEXT_MUTE, width=1)

    # ---- 掌托分隔线
    c.create_line(x0 + w * 0.10, split, x1 - w * 0.10, split, fill=BORDER)

    # ---- 侧键合计（中下部）
    if buttons == 5:
        side_total = sum(counts.get(v, 0) for v in (0x104, 0x105))
        if side_total:
            sy = split + (y1 - split) * 0.45
            c.create_text(cx, sy - 2, text=str(side_total), fill=TEXT,
                          font=(FONT_MONO, 8, "bold"))
            c.create_text(cx, sy + 9, text="侧键", fill=TEXT_MUTE,
                          font=(FONT_UI, 5))


def draw_calendar(c, x0, y0, x1, y1, year, month, totals):
    """日历热力图：每格一天，按当月最大值分档。固定 6 行，避免行高跳动。"""
    cols = 7
    days = calendar.monthrange(year, month)[1]
    first_weekday = date(year, month, 1).weekday()      # 0 = 周一
    rows = 6
    cw = (x1 - x0) / cols
    ch = (y1 - y0) / rows
    gap = 2.0
    best = max(totals.values()) if totals else 0
    for d in range(1, days + 1):
        key = date(year, month, d).isoformat()
        n = totals.get(key, 0)
        lvl = heat_level(n, best)
        idx = first_weekday + d - 1
        r, col = divmod(idx, cols)
        cx0 = x0 + col * cw + gap
        cy0 = y0 + r * ch + gap
        cx1 = x0 + (col + 1) * cw - gap
        cy1 = y0 + (r + 1) * ch - gap
        c.create_polygon(rounded_pts(cx0, cy0, cx1, cy1, min(4, (cx1 - cx0) * 0.22)),
                         fill=HEAT_FILL[lvl], outline=BORDER_SOFT, width=1)
        c.create_text(cx0 + 3, cy0 + 2, text=str(d), anchor="nw",
                      fill=HEAT_TEXT[lvl], font=(FONT_UI, 6))
    names = "一二三四五六日"
    for i, nm in enumerate(names):
        c.create_text(x0 + i * cw + cw / 2.0, y0 - 10, text=nm,
                      fill=TEXT_MUTE, font=(FONT_UI, 7))


# ---------------------------------------------------------------- 对话框

class Dialog(tk.Toplevel):
    def __init__(self, parent, title, message, confirm=False):
        tk.Toplevel.__init__(self, parent)
        self.result = False
        self.title(title)
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(parent)
        self.attributes("-topmost", True)
        try:
            self.grab_set()
        except tk.TclError:
            pass

        body = tk.Frame(self, bg=BG, padx=22, pady=18)
        body.pack(fill="both", expand=True)
        tk.Label(body, text=title, bg=BG, fg=TEXT, font=(FONT_UI, 11, "bold"),
                 anchor="w").pack(fill="x")
        tk.Label(body, text=message, bg=BG, fg=TEXT_DIM, font=(FONT_UI, 9),
                 justify="left", anchor="w", wraplength=460).pack(fill="x", pady=(10, 16))
        bar = tk.Frame(body, bg=BG)
        bar.pack(fill="x")
        if confirm:
            Pill(bar, "确定", self._ok, kind="accent", active=True,
                 bg=BG).pack(side="right", padx=(8, 0))
            Pill(bar, "取消", self._cancel, bg=BG).pack(side="right")
        else:
            Pill(bar, "好", self._ok, kind="accent", active=True, bg=BG).pack(side="right")

        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self._cancel())
        self.update_idletasks()
        try:
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            pw, ph = parent.winfo_width(), parent.winfo_height()
            w, h = self.winfo_width(), self.winfo_height()
            self.geometry("+%d+%d" % (max(0, px + (pw - w) // 2), max(0, py + (ph - h) // 3)))
        except tk.TclError:
            pass
        self.wait_window(self)

    def _ok(self):
        self.result = True
        self.destroy()

    def _cancel(self):
        self.result = False
        self.destroy()


class TextPrompt(tk.Toplevel):
    """暗色单行输入框，用来给热键起自定义名字。"""

    def __init__(self, parent, title, message, initial=""):
        tk.Toplevel.__init__(self, parent)
        self.result = None
        self.title(title)
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(parent)
        self.attributes("-topmost", True)
        try:
            self.grab_set()
        except tk.TclError:
            pass

        body = tk.Frame(self, bg=BG, padx=22, pady=18)
        body.pack(fill="both", expand=True)
        tk.Label(body, text=title, bg=BG, fg=TEXT, font=(FONT_UI, 11, "bold"),
                 anchor="w").pack(fill="x")
        tk.Label(body, text=message, bg=BG, fg=TEXT_DIM, font=(FONT_UI, 9),
                 justify="left", anchor="w", wraplength=360).pack(fill="x", pady=(8, 12))

        entry = tk.Entry(body, bg=PANEL_2, fg=TEXT, insertbackground=TEXT,
                         relief="flat", font=(FONT_UI, 10), width=28,
                         highlightthickness=1, highlightbackground=BORDER,
                         highlightcolor=ACCENT)
        entry.pack(fill="x", ipady=6)
        entry.insert(0, initial or "")
        entry.select_range(0, "end")
        entry.focus_set()

        bar = tk.Frame(body, bg=BG)
        bar.pack(fill="x", pady=(14, 0))
        Pill(bar, "确定", self._ok, kind="accent", active=True,
             bg=BG).pack(side="right", padx=(8, 0))
        Pill(bar, "取消", self._cancel, bg=BG).pack(side="right")

        self._entry = entry
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self._cancel())
        self.update_idletasks()
        try:
            px, py = parent.winfo_rootx(), parent.winfo_rooty()
            pw, ph = parent.winfo_width(), parent.winfo_height()
            w, h = self.winfo_width(), self.winfo_height()
            self.geometry("+%d+%d" % (max(0, px + (pw - w) // 2), max(0, py + (ph - h) // 3)))
        except tk.TclError:
            pass
        self.wait_window(self)

    def _ok(self):
        self.result = self._entry.get()
        self.destroy()

    def _cancel(self):
        self.result = None
        self.destroy()


# ---------------------------------------------------------------- 关于窗口的工具

def silence_tk(root):
    try:
        root.bell = lambda *a, **k: None
    except Exception:
        pass


def set_whale_icon(root, color="#7dd3fc"):
    try:
        s = 32
        img = tk.PhotoImage(width=s, height=s)
        img.put(BG, to=(0, 0, s, s))
        for y in range(s):
            for x in range(s):
                if _whale_pixel(x, y, s):
                    img.put(color, (x, y))
        root.iconphoto(False, img)
        root._whale_icon = img
        return img
    except Exception:
        return None


def _whale_pixel(x, y, s):
    cx, cy = s * 0.46, s * 0.55
    rx, ry = s * 0.30, s * 0.20
    in_body = ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1.0
    tx, ty = x - s * 0.74, y - s * 0.42
    in_tail = (-0.02 <= tx / s <= 0.26) and (-0.16 <= ty / s <= 0.10) and (tx / s + ty / s > -0.08)
    eye = ((x - s * 0.30) ** 2 + (y - s * 0.47) ** 2) <= (s * 0.045) ** 2
    return (in_body or in_tail) and not eye


def dark_titlebar(root, color):
    try:
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        if not hwnd:
            hwnd = root.winfo_id()
        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long
        dwm.DwmSetWindowAttribute.argtypes = (ctypes.c_void_p, ctypes.c_uint,
                                              ctypes.c_void_p, ctypes.c_uint)
        r, g, b = (int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16))
        col = ctypes.c_uint(r | (g << 8) | (b << 16))
        for attr in (35, 34):
            dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr,
                                      ctypes.byref(col), ctypes.sizeof(col))
        dark = ctypes.c_int(1)
        for attr in (20, 19):
            dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr,
                                      ctypes.byref(dark), ctypes.sizeof(dark))
        user32 = ctypes.windll.user32
        user32.SetWindowPos.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                        ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_uint)
        user32.SetWindowPos(ctypes.c_void_p(hwnd), None, 0, 0, 0, 0, 0x0027 | 0x0002)
    except Exception:
        pass


# ---------------------------------------------------------------- 主程序

class StatsApp(object):
    def __init__(self, root, cfg=None, store=None, selftest=False):
        self.root = root
        self.selftest = selftest
        self.cfg = cfg or load_cfg()
        self.store = store or Store(db_path_for(self.cfg))
        self.q = queue.Queue()
        self.pending = {}
        self.recent = deque(maxlen=HOTKEY_MAX)
        self.today = date.today().isoformat()
        self.page = "主页"
        self.period = "日"
        self.anchor = date.today()
        self.view_counts = {}
        self.best = 0
        self.mouse_view = {}
        self.board_page = None
        self.rects, self.texts, self.labels = {}, {}, {}
        self.compact_win = None
        self.chips = []
        self.gear_button = None
        self.pin_button = None
        self.mode_button = None
        self._draw_job = None

        self.var_topmost = bool(self.cfg.get("topmost", True))
        self.mouse_buttons = int(self.cfg.get("mouse_buttons", 5))
        self.hotkeys = list(self.cfg.get("hotkeys") or [])
        self.hotkey_size = int(self.cfg.get("hotkey_size", 3))
        self.ui_scale = float(self.cfg.get("ui_scale", 1.0))
        self.key_overrides = dict(self.cfg.get("key_overrides") or {})
        self.mouse_offset = dict(self.cfg.get("mouse_offset")
                                 or {"dx": 0.0, "dy": 0.0, "dw": 0.0})
        self.edit_mode = False
        self._edit_vk = None
        self._drag = None            # 拖动中：{"mode","vk","sx","sy","base"} 

        root.title(APP_NAME)
        root.configure(bg=BG)
        self._apply_window_size(initial=True)

        self.font_key = (FONT_UI, 7)
        self.font_num = (FONT_MONO, 9, "bold")
        self.font_ui = (FONT_UI, 9)
        self.font_card_v = (FONT_UI, 15, "bold")

        self.build_ui()
        self.apply_topmost()
        root.update_idletasks()
        silence_tk(root)
        set_whale_icon(root)
        dark_titlebar(root, BG)
        root.after(120, lambda: dark_titlebar(root, BG))

        self.hook = InputHook(self.q, repeat_ms=int(self.cfg.get("repeat_ms", 0)),
                              mouse_on=True, mouse_buttons=self.mouse_buttons)
        self.hook.start()
        self.hook.ready.wait(timeout=3.0)

        self.tray = Tray(self.show_window, self.quit_app)
        self.tray.add()
        self.tray.set_icon(self._make_tray_hicon())

        if self.cfg.get("compact"):
            self.enter_compact(initial=True)

        self.show_page("主页")
        self.refresh(force=True)
        root.after(200, self.pump)
        root.protocol("WM_DELETE_WINDOW", self.hide_window)

    # ---------------------------------------------------------- 托盘图标
    def _make_tray_hicon(self):
        """用 GDI 画一只小鲸鱼当托盘图标。"""
        try:
            u = ctypes.windll.user32
            gdi = ctypes.windll.gdi32
            S = 32
            hdc = u.GetDC(None)
            mdc = gdi.CreateCompatibleDC(hdc)
            color_bmp = gdi.CreateCompatibleBitmap(hdc, S, S)
            gdi.SelectObject(mdc, color_bmp)

            # 背景：深色圆角方块
            bg_brush = gdi.CreateSolidBrush(0x121008)      # BGR 深色
            rect = wintypes.RECT(0, 0, S, S)
            u.FillRect(mdc, ctypes.byref(rect), bg_brush)
            gdi.DeleteObject(bg_brush)

            # 鲸鱼：身体椭圆 + 尾巴
            body = gdi.CreateSolidBrush(0xFCD37D)          # BGR -> #7dd3fc
            old = gdi.SelectObject(mdc, body)
            gdi.Ellipse(mdc, 6, 12, 24, 25)
            pts = (wintypes.POINT * 3)(wintypes.POINT(23, 16),
                                       wintypes.POINT(31, 10),
                                       wintypes.POINT(24, 24))
            gdi.Polygon(mdc, pts, 3)
            gdi.SelectObject(mdc, old)
            gdi.DeleteObject(body)

            # 眼睛
            eye = gdi.CreateSolidBrush(0x121008)
            old2 = gdi.SelectObject(mdc, eye)
            gdi.Ellipse(mdc, 10, 17, 13, 20)
            gdi.SelectObject(mdc, old2)
            gdi.DeleteObject(eye)

            # 掩码位图
            mask = gdi.CreateBitmap(S, S, 1, 1, None)
            maskdc = gdi.CreateCompatibleDC(hdc)
            gdi.SelectObject(maskdc, mask)
            white = gdi.CreateSolidBrush(0xFFFFFF)
            u.FillRect(maskdc, ctypes.byref(rect), white)
            gdi.DeleteObject(white)

            class ICONINFO(ctypes.Structure):
                _fields_ = [("fIcon", wintypes.BOOL), ("xHotspot", wintypes.DWORD),
                            ("yHotspot", wintypes.DWORD), ("hbmMask", ctypes.c_void_p),
                            ("hbmColor", ctypes.c_void_p)]

            ii = ICONINFO(True, 0, 0, mask, color_bmp)
            u.CreateIconIndirect.restype = ctypes.c_void_p
            hicon = u.CreateIconIndirect(ctypes.byref(ii))

            gdi.DeleteObject(mask)
            gdi.DeleteDC(maskdc)
            gdi.DeleteObject(color_bmp)
            gdi.DeleteDC(mdc)
            u.ReleaseDC(None, hdc)
            return hicon or None
        except Exception:
            return None

    # ---------------------------------------------------------- 顶栏
    def build_ui(self):
        root = self.root
        top = tk.Frame(root, bg=BG, padx=18, pady=12)
        top.pack(fill="x")
        tabs = tk.Frame(top, bg=BG)
        tabs.pack(side="left")
        self.tab_buttons = {}
        for name in ("主页", "统计", "设置"):
            b = Pill(tabs, name, lambda n=name: self.show_page(n), width=72,
                     height=32, radius=16, bg=BG, font=(FONT_UI, 10))
            b.pack(side="left", padx=(0, 8))
            self.tab_buttons[name] = b

        right = tk.Frame(top, bg=BG)
        right.pack(side="right")
        # 快速切换 普通 / 简略 模式
        self.mode_button = IconButton(right, self._draw_mode_icon,
                                      command=self.on_toggle_compact, size=32, bg=BG)
        self.mode_button.pack(side="right", padx=(8, 0))
        # 置顶：关=斜着的空心图钉，开=尖头向下的实心图钉
        self.top_pin = IconButton(right, self._draw_pin_icon,
                                  command=self.on_toggle_topmost, size=32, bg=BG)
        self.top_pin.pack(side="right")

        self.body = tk.Frame(root, bg=BG)
        self.body.pack(fill="both", expand=True, padx=18, pady=(0, 14))
        self.page_home = tk.Frame(self.body, bg=BG)
        self.page_stats = tk.Frame(self.body, bg=BG)
        self.page_settings = tk.Frame(self.body, bg=BG)
        self.build_home_page()
        self.build_stats_page()
        self.build_settings_page()

    def _draw_pin_icon(self, c, cx, cy, size, col):
        draw_pin(c, cx, cy, size, col, self.var_topmost)

    def _draw_mode_icon(self, c, cx, cy, size, col):
        draw_mode_swap(c, cx, cy, size, col, self.compact_win is not None)

    # ---------------------------------------------------------- 卡片
    def card(self, parent, title, value="", sub=""):
        box = tk.Frame(parent, bg=PANEL, padx=16, pady=12,
                       highlightthickness=1, highlightbackground=BORDER_SOFT)
        tk.Label(box, text=title, bg=PANEL, fg=TEXT_DIM, font=(FONT_UI, 8),
                 anchor="w").pack(fill="x")
        val = tk.Label(box, text=value, bg=PANEL, fg=TEXT, font=self.font_card_v, anchor="w")
        val.pack(fill="x", pady=(4, 0))
        sb = tk.Label(box, text=sub, bg=PANEL, fg=TEXT_MUTE, font=(FONT_UI, 8), anchor="w")
        sb.pack(fill="x")
        return box, val, sb

    # ---------------------------------------------------------- 主页
    def build_home_page(self):
        p = self.page_home
        cards = tk.Frame(p, bg=BG)
        cards.pack(fill="x", pady=(0, 12))
        self.h_today_box, self.h_today, self.h_today_sub = self.card(
            cards, "今日按键", "0 次", "只统计今天")
        self.h_hot_box, self.h_hot, self.h_hot_sub = self.card(
            cards, "今日最热键 Top 3", "—", "")
        self.h_days_box, self.h_days, self.h_days_sub = self.card(
            cards, "使用总天数", "0 天", "")
        for i, b in enumerate((self.h_today_box, self.h_hot_box, self.h_days_box)):
            b.pack(side="left", fill="both", expand=True, padx=(0 if i == 0 else 10, 0))

        holder = tk.Frame(p, bg=PANEL, padx=8, pady=8,
                          highlightthickness=1, highlightbackground=BORDER_SOFT)
        holder.pack(fill="both", expand=True)
        self.home_canvas = tk.Canvas(holder, bg=PANEL, highlightthickness=0, bd=0)
        self.home_canvas.pack(fill="both", expand=True)
        self.home_canvas.bind("<Configure>", lambda _e: self.draw_home())
        self._bind_board(self.home_canvas)

        foot = tk.Frame(p, bg=BG)
        foot.pack(fill="x", pady=(8, 0))
        self.home_detail = tk.Label(
            foot, text="", bg=BG, fg=TEXT_MUTE, font=(FONT_UI, 8), anchor="w")
        self.home_detail.pack(fill="x")

    def _bind_board(self, canvas):
        """键盘画布的鼠标事件统一入口：编辑模式走拖动，平时走悬停 + 右键。"""
        canvas.bind("<ButtonPress-1>", lambda e: self._on_press(canvas, e))
        canvas.bind("<B1-Motion>", lambda e: self._on_motion(canvas, e))
        canvas.bind("<ButtonRelease-1>", lambda e: self._on_release(canvas, e))
        canvas.bind("<Double-Button-1>", lambda e: self._on_double(canvas, e))
        canvas.bind("<Button-3>", self.on_board_right_click)
        canvas.bind("<Motion>", lambda e: self._on_move(canvas, e))
        canvas.bind("<Leave>", lambda _e: self._hover_clear())

    def _on_press(self, canvas, evt):
        if self.edit_mode:
            self.on_edit_press(evt)
        else:
            self.on_left_click(evt)

    def _on_motion(self, canvas, evt):
        if self.edit_mode:
            self.on_edit_motion(evt)
        else:
            self.on_hover(evt)

    def _on_release(self, canvas, evt):
        if self.edit_mode:
            self.on_edit_release(evt)

    def _on_double(self, canvas, evt):
        if self.edit_mode:
            self.on_edit_double(evt)

    def _on_move(self, canvas, evt):
        """编辑模式下改光标形状，提示哪里能拖大。"""
        if not self.edit_mode:
            self.on_hover(evt)
            return
        vk = self.key_at_xy(canvas, evt.x, evt.y, self._edit_rects())
        if vk is not None and self._hit_scale_handle(canvas, evt.x, evt.y) == vk:
            canvas.configure(cursor="size_nw_se")
        elif vk is not None:
            canvas.configure(cursor="fleur")
        else:
            canvas.configure(cursor="")

    def on_home_click(self, evt):
        vk = self.key_at_xy(self.home_canvas, evt.x, evt.y, self.home_rects)
        if vk is None:
            return
        n = self.view_counts.get(vk, 0)
        self.home_detail.configure(text="%s · 今日 %s 次" % (key_name(vk), f"{n:,}"))

    # ---------------------------------------------------------- 统计页
    def build_stats_page(self):
        p = self.page_stats
        bar = tk.Frame(p, bg=BG)
        bar.pack(fill="x", pady=(0, 10))

        seg = tk.Frame(bar, bg=BG)
        seg.pack(side="left")
        self.period_buttons = {}
        for name in ("日", "月", "年"):
            b = Pill(seg, name, lambda n=name: self.set_period(n), width=50,
                     height=30, radius=15, bg=BG)
            b.pack(side="left", padx=(0, 6))
            self.period_buttons[name] = b

        nav = tk.Frame(bar, bg=BG)
        nav.pack(side="left", padx=(6, 0))
        self.btn_prev = Pill(nav, "‹", lambda: self.step(-1), width=30, height=30,
                             radius=15, bg=BG, font=(FONT_UI, 12))
        self.btn_prev.pack(side="left", padx=(0, 4))
        self.btn_next = Pill(nav, "›", lambda: self.step(1), width=30, height=30,
                             radius=15, bg=BG, font=(FONT_UI, 12))
        self.btn_next.pack(side="left", padx=(0, 10))
        self.range_label = tk.Label(bar, text="", bg=BG, fg=TEXT, font=(FONT_UI, 12, "bold"))
        self.range_label.pack(side="left")

        split = tk.Frame(p, bg=BG)
        split.pack(fill="both", expand=True)

        left = tk.Frame(split, bg=PANEL, padx=8, pady=8,
                        highlightthickness=1, highlightbackground=BORDER_SOFT)
        left.pack(side="left", fill="both", expand=True)
        self.canvas = tk.Canvas(left, bg=PANEL, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.on_canvas_resize)
        self._bind_board(self.canvas)

        right = tk.Frame(split, bg=PANEL, padx=12, pady=10, width=330,
                         highlightthickness=1, highlightbackground=BORDER_SOFT)
        right.pack(side="right", fill="y", padx=(12, 0))
        right.pack_propagate(False)
        tk.Label(right, text="按键总数热力图", bg=PANEL, fg=TEXT_DIM,
                 font=(FONT_UI, 8), anchor="w").pack(fill="x")
        self.heat_value = tk.Label(right, text="0", bg=PANEL, fg=TEXT,
                                   font=(FONT_UI, 20, "bold"), anchor="w")
        self.heat_value.pack(fill="x", pady=(2, 8))
        self.cal_canvas = tk.Canvas(right, bg=PANEL, height=240,
                                    highlightthickness=0, bd=0)
        self.cal_canvas.pack(fill="x")
        self.cal_canvas.bind("<Configure>", lambda _e: self.draw_calendar_view())
        self.cal_legend = tk.Label(right, text="少 ▢▢▢▢▢ 多", bg=PANEL, fg=TEXT_MUTE,
                                   font=(FONT_UI, 7), anchor="w")
        self.cal_legend.pack(fill="x", pady=(6, 0))

        self.detail_label = tk.Label(p, text="", bg=BG, fg=TEXT_MUTE,
                                     font=(FONT_UI, 8), anchor="w")
        self.detail_label.pack(fill="x", pady=(8, 0))
        self.status_label = tk.Label(p, text="", bg=BG, fg=TEXT_MUTE,
                                     font=(FONT_UI, 8), anchor="w")
        self.status_label.pack(fill="x", pady=(2, 0))

    # ---------------------------------------------------------- 设置页
    def setting_row(self, parent, title, desc, make_control=None):
        row = tk.Frame(parent, bg=PANEL, padx=16, pady=12,
                       highlightthickness=1, highlightbackground=BORDER_SOFT)
        row.pack(fill="x", pady=(0, 8))
        row.columnconfigure(0, weight=1)
        left = tk.Frame(row, bg=PANEL)
        left.grid(row=0, column=0, sticky="w")
        tk.Label(left, text=title, bg=PANEL, fg=TEXT, font=(FONT_UI, 10),
                 anchor="w").pack(fill="x")
        if desc:
            tk.Label(left, text=desc, bg=PANEL, fg=TEXT_MUTE, font=(FONT_UI, 8),
                     anchor="w").pack(fill="x", pady=(3, 0))
        widget = make_control(row) if make_control else None
        if widget is not None:
            widget.grid(row=0, column=1, sticky="e", padx=(16, 0))
        return row, widget

    def build_settings_page(self):
        p = self.page_settings
        wrap = tk.Frame(p, bg=BG)
        wrap.pack(fill="both", expand=True)

        tk.Label(wrap, text="简略模式", bg=BG, fg=TEXT_DIM, font=(FONT_UI, 8),
                 anchor="w").pack(fill="x", pady=(0, 6))

        def size_controls(par):
            box = tk.Frame(par, bg=PANEL)
            self.btn_size_down = Pill(box, "−", command=lambda: self.change_hotkey_size(-1),
                                      width=34, height=30, radius=15, bg=PANEL,
                                      font=(FONT_UI, 12))
            self.btn_size_down.pack(side="left")
            self.btn_size_val = Pill(box, "3 个", width=64, height=30, radius=15, bg=PANEL)
            self.btn_size_val.pack(side="left", padx=6)
            self.btn_size_up = Pill(box, "+", command=lambda: self.change_hotkey_size(1),
                                    width=34, height=30, radius=15, bg=PANEL,
                                    font=(FONT_UI, 12))
            self.btn_size_up.pack(side="left")
            return box
        self.setting_row(wrap, "简略窗显示键数",
                         "小窗里显示最近按下的几个键（3 ~ 6）", size_controls)

        tk.Label(wrap, text="显示与布局", bg=BG, fg=TEXT_DIM, font=(FONT_UI, 8),
                 anchor="w").pack(fill="x", pady=(12, 6))

        def scale_controls(par):
            box = tk.Frame(par, bg=PANEL)
            self.btn_scale_down = Pill(box, "−",
                                       command=lambda: self.change_ui_scale(-UI_SCALE_STEP),
                                       width=34, height=30, radius=15, bg=PANEL,
                                       font=(FONT_UI, 12))
            self.btn_scale_down.pack(side="left")
            self.btn_scale_val = Pill(box, "100%", width=68, height=30, radius=15, bg=PANEL)
            self.btn_scale_val.pack(side="left", padx=6)
            self.btn_scale_up = Pill(box, "+",
                                     command=lambda: self.change_ui_scale(UI_SCALE_STEP),
                                     width=34, height=30, radius=15, bg=PANEL,
                                     font=(FONT_UI, 12))
            self.btn_scale_up.pack(side="left", padx=(0, 8))
            Pill(box, "重置", command=self.reset_ui_scale, width=56, height=30,
                 radius=15, bg=PANEL).pack(side="left")
            return box
        self.setting_row(wrap, "缩放比例",
                         "键盘、鼠标、字号一起等比缩放；窗口再大也只留白，不拉伸变形",
                         scale_controls)

        def edit_controls(par):
            box = tk.Frame(par, bg=PANEL)
            self.btn_edit = Pill(box, "", command=self.on_toggle_edit_mode, width=76,
                                 height=30, radius=15, bg=PANEL)
            self.btn_edit.pack(side="left", padx=(0, 8))
            Pill(box, "复位全部键位", command=self.reset_key_layout, width=104, height=30,
                 radius=15, bg=PANEL).pack(side="left")
            return box
        self.setting_row(wrap, "编辑模式",
                         "拖键帽 / 拖鼠标改位置，拖右下角改大小；双击单个复位",
                         edit_controls)

        self.edit_hint = tk.Label(wrap, text="", bg=BG, fg=MINT, font=(FONT_UI, 8),
                                  anchor="w")
        self.edit_hint.pack(fill="x", pady=(0, 8))

        tk.Label(wrap, text="数据", bg=BG, fg=TEXT_DIM, font=(FONT_UI, 8),
                 anchor="w").pack(fill="x", pady=(12, 6))

        def folder_controls(par):
            box = tk.Frame(par, bg=PANEL)
            Pill(box, "打开文件夹", self.on_open_data_dir, width=96, height=30,
                 radius=15, bg=PANEL).pack(side="left", padx=(0, 8))
            Pill(box, "更改路径…", self.on_change_data_dir, width=96, height=30,
                 radius=15, bg=PANEL).pack(side="left")
            return box
        self.setting_row(wrap, "数据文件夹",
                         "库文件所在位置；也可以放到移动硬盘随插随用", folder_controls)

        def migrate_controls(par):
            box = tk.Frame(par, bg=PANEL)
            self.btn_migrate = Pill(box, "", command=self.on_toggle_migrate,
                                    width=76, height=30, radius=15, bg=PANEL)
            self.btn_migrate.pack(side="left")
            return box
        self.setting_row(wrap, "改路径时自动迁移",
                         "换文件夹时把现有数据一起搬过去，不丢历史", migrate_controls)

        def csv_controls(par):
            box = tk.Frame(par, bg=PANEL)
            Pill(box, "导出 CSV", self.on_export, width=90, height=30,
                 radius=15, bg=PANEL).pack(side="left", padx=(0, 8))
            Pill(box, "导入 CSV", self.on_import, width=90, height=30,
                 radius=15, bg=PANEL).pack(side="left")
            return box
        self.setting_row(wrap, "CSV 导入 / 导出",
                         "导出为 date,vk,key,count；导入与现有次数累加", csv_controls)

        def reset_controls(par):
            box = tk.Frame(par, bg=PANEL)
            Pill(box, "重置今日", self.on_reset_today, width=90, height=30,
                 radius=15, bg=PANEL).pack(side="left", padx=(0, 8))
            Pill(box, "清空全部", self.on_reset_all, width=90, height=30,
                 radius=15, bg=PANEL).pack(side="left")
            return box
        self.setting_row(wrap, "重置", "重置只删除计数，不动程序本身", reset_controls)

        tk.Label(wrap, text="关于", bg=BG, fg=TEXT_DIM, font=(FONT_UI, 8),
                 anchor="w").pack(fill="x", pady=(12, 6))
        self.setting_row(wrap, "使用说明 / 隐私",
                         "只记次数，不记录输入内容、窗口标题或任何文本",
                         lambda par: Pill(par, "使用说明", self.on_help, width=90,
                                          height=30, radius=15, bg=PANEL))
        self.data_path_label = tk.Label(wrap, text="", bg=BG, fg=TEXT_MUTE,
                                        font=(FONT_UI, 8), anchor="w")
        self.data_path_label.pack(fill="x", pady=(10, 0))

    # ---------------------------------------------------------- 页面切换
    def show_page(self, name):
        self.page = name
        for n, b in self.tab_buttons.items():
            b.set_active(n == name)
        for pg in (self.page_home, self.page_stats, self.page_settings):
            pg.pack_forget()
        if name == "主页":
            self.page_home.pack(fill="both", expand=True)
        elif name == "统计":
            self.page_stats.pack(fill="both", expand=True)
        else:
            self.page_settings.pack(fill="both", expand=True)
            self.board_page = None
        self.root.update_idletasks()
        if name == "主页":
            self.draw_home()
        elif name == "统计":
            self.draw_board()
            self.draw_calendar_view()
        self.sync_setting_controls()

    def sync_setting_controls(self):
        try:
            self.btn_size_val.set_text("%d 个" % self.hotkey_size, active=False)
            self.btn_size_down.set_enabled(self.hotkey_size > HOTKEY_MIN)
            self.btn_size_up.set_enabled(self.hotkey_size < HOTKEY_MAX)
            self.btn_scale_val.set_text("%d%%" % int(round(self.ui_scale * 100)),
                                        active=False)
            self.btn_scale_down.set_enabled(self.ui_scale > UI_SCALE_MIN + 1e-9)
            self.btn_scale_up.set_enabled(self.ui_scale < UI_SCALE_MAX - 1e-9)
            self.btn_edit.set_text("编辑中" if self.edit_mode else "已关闭",
                                   active=self.edit_mode)
            if self.edit_mode:
                n = len(self.key_overrides)
                mo = self.mouse_offset or {}
                moved = (abs(mo.get("dx", 0)) > 1e-6 or abs(mo.get("dy", 0)) > 1e-6
                         or abs(mo.get("dw", 0)) > 1e-6)
                self.edit_hint.configure(
                    text=("编辑中：拖键帽或鼠标改位置，拖右下角改大小，双击复位。"
                          "已调整 %d 个键%s（键帽恒为正方形，宽高同比）"
                          % (n, "，鼠标已移动" if moved else "")))
            else:
                self.edit_hint.configure(text="")
            self.btn_migrate.set_text("已开启" if self.cfg.get("auto_migrate") else "已关闭",
                                      active=bool(self.cfg.get("auto_migrate")))
            self.data_path_label.configure(text="数据文件：%s" % self._db_path())
        except tk.TclError:
            pass

    def _db_path(self):
        return getattr(self.store, "path", "")

    # ---------------------------------------------------------- 简略模式
    def build_compact(self):
        win = tk.Toplevel(self.root)
        win.title(APP_NAME)
        win.configure(bg=BG)
        win.resizable(False, False)
        win.attributes("-topmost", bool(self.var_topmost))
        win.protocol("WM_DELETE_WINDOW", self.exit_compact)

        frame = tk.Frame(win, bg=PANEL, padx=10, pady=8,
                         highlightthickness=1, highlightbackground=BORDER_SOFT)
        frame.pack(padx=8, pady=8)
        whale = tk.Canvas(frame, width=26, height=26, bg=PANEL, highlightthickness=0, bd=0)
        whale.pack(side="left", padx=(0, 8))
        draw_whale(whale, 13, 14, 26, "#7dd3fc")

        self.chip_holder = tk.Frame(frame, bg=PANEL)
        self.chip_holder.pack(side="left")
        self.chips = []
        self.rebuild_chips()

        self.gear_button = IconButton(
            frame, lambda c, x, y, s, col: draw_gear(c, x, y, s, col),
            command=lambda: self.open_settings_menu(self.gear_button), size=32, bg=PANEL)
        self.gear_button.pack(side="left", padx=(8, 0))
        self.pin_button = IconButton(
            frame, self._draw_pin_icon,
            command=self.on_toggle_topmost, size=32, bg=PANEL)
        self.pin_button.pack(side="left", padx=(6, 0))
        self.mode_button_c = IconButton(
            frame, self._draw_mode_icon, command=self.exit_compact, size=32, bg=PANEL)
        self.mode_button_c.pack(side="left", padx=(6, 0))

        self.compact_win = win
        self.update_compact()
        try:
            win.update_idletasks()
            set_whale_icon(win)
        except Exception:
            pass
        dark_titlebar(win, BG)
        try:
            win.update_idletasks()
            x = int(win.winfo_screenwidth()) - win.winfo_width() - 40
            win.geometry("+%d+%d" % (max(0, x), 60))
        except tk.TclError:
            pass

    def rebuild_chips(self):
        """按 hotkey_size 重建格子（3~6 个）。"""
        if not hasattr(self, "chip_holder") or not self.chip_holder.winfo_exists():
            return
        for chip in self.chips:
            try:
                chip.destroy()
            except tk.TclError:
                pass
        self.chips = []
        for _ in range(self.hotkey_size):
            chip = tk.Canvas(self.chip_holder, width=48, height=44, bg=PANEL,
                             highlightthickness=0, bd=0)
            chip.pack(side="left", padx=2)
            self.chips.append(chip)

    def render_chip(self, chip, label):
        chip.delete("all")
        w = int(chip.cget("width"))
        h = int(chip.cget("height"))
        if label is None:
            chip.create_polygon(rounded_pts(1, 1, w - 1, h - 1, 11),
                                fill=PANEL_2, outline=BORDER_SOFT, width=1)
            chip.create_text(w / 2.0, h / 2.0, text="—", fill=TEXT_MUTE,
                             font=(FONT_UI, 10))
            return
        chip.create_polygon(rounded_pts(1, 1, w - 1, h - 1, 11),
                            fill=ACCENT_SOFT, outline=ACCENT, width=1)
        font = (FONT_UI, 10, "bold") if len(label) <= 2 else (
            (FONT_UI, 8, "bold") if len(label) <= 3 else (FONT_UI, 7, "bold"))
        chip.create_text(w / 2.0, h / 2.0, text=label, fill=TEXT, font=font)

    def enter_compact(self, initial=False):
        if self.compact_win is None or not self.compact_win.winfo_exists():
            self.build_compact()
        self.compact_win.deiconify()
        self.compact_win.attributes("-topmost", bool(self.var_topmost))
        self.root.withdraw()
        self.cfg["compact"] = True
        save_cfg(self.cfg)
        self.sync_setting_controls()

    def exit_compact(self):
        if self.compact_win is not None:
            try:
                self.compact_win.destroy()
            except tk.TclError:
                pass
            self.compact_win = None
        self.chips = []
        self.gear_button = None
        self.pin_button = None
        self.root.deiconify()
        self.cfg["compact"] = False
        save_cfg(self.cfg)
        self.sync_setting_controls()
        self.refresh(force=True)

    def update_compact(self):
        if self.compact_win is None or not self.compact_win.winfo_exists():
            return
        if len(self.chips) != self.hotkey_size:
            self.rebuild_chips()
        recent = list(self.recent)
        for i, chip in enumerate(self.chips):
            self.render_chip(chip, self.hotkey_label(recent[i]) if i < len(recent) else None)

    def hotkey_record(self, vk):
        for rec in self.hotkeys:
            if rec.get("vk") == vk:
                return rec
        return None

    def hotkey_label(self, vk):
        """有自定义名字就用名字，否则用键名。"""
        rec = self.hotkey_record(vk)
        if rec and (rec.get("name") or "").strip():
            return rec["name"].strip()
        return key_name(vk)

    # ---------------------------------------------------------- 周期
    def set_period(self, p):
        self.period = p
        self.refresh(force=True)

    def step(self, delta):
        p, d = self.period, self.anchor
        if p == "日":
            self.anchor = d + timedelta(days=delta)
        elif p == "月":
            y, m = d.year, d.month + delta
            if m < 1:
                y, m = y - 1, 12
            elif m > 12:
                y, m = y + 1, 1
            self.anchor = date(y, m, min(d.day, calendar.monthrange(y, m)[1]))
        else:
            y = d.year + delta
            self.anchor = date(y, d.month, min(d.day, calendar.monthrange(y, d.month)[1]))
        self.refresh(force=True)

    def current_range(self):
        p, d = self.period, self.anchor
        if p == "日":
            s = e = d
        elif p == "月":
            s = d.replace(day=1)
            e = s.replace(day=calendar.monthrange(s.year, s.month)[1])
        else:
            s = d.replace(month=1, day=1)
            e = d.replace(month=12, day=31)
        return (s.isoformat(), e.isoformat())

    def range_text(self):
        p, d = self.period, self.anchor
        if p == "日":
            return d.isoformat()
        if p == "月":
            return "%d 年 %d 月" % (d.year, d.month)
        return "%d 年" % d.year

    # ---------------------------------------------------------- 刷新
    def reload_counts(self):
        start, end = self.current_range()
        self.view_counts = self.store.range_counts(start, end)
        self.best = max(self.view_counts.values()) if self.view_counts else 0
        self.mouse_view = self.store.mouse_counts(start, end)

    def refresh(self, force=False):
        self.reload_counts()
        self.range_label.configure(text=self.range_text())
        for p, b in self.period_buttons.items():
            b.set_active(p == self.period)
        start, end = self.current_range()
        total = sum(self.view_counts.values())
        self.heat_value.configure(text="%s" % f"{total:,}")

        # 主页三卡
        today_n = self.store.day_total(self.today)
        self.h_today.configure(text="%s 次" % f"{today_n:,}")
        today_counts = self.store.range_counts(self.today, self.today)
        top3 = sorted(today_counts.items(), key=lambda kv: kv[1], reverse=True)[:3]
        if top3:
            self.h_hot.configure(text="  ".join("%s" % key_name(vk) for vk, _n in top3))
            self.h_hot_sub.configure(
                text=" · ".join("%s %s 次" % (key_name(vk), f"{n:,}") for vk, n in top3))
        else:
            self.h_hot.configure(text="—")
            self.h_hot_sub.configure(text="今天还没有按键")
        self.h_days.configure(text="%d 天" % self.store.active_days())

        self.draw_home()
        self.draw_board()
        self.draw_calendar_view()
        self.update_compact()
        self.update_status()
    def refresh_live(self):
        prev_best = self.best
        self.reload_counts()
        today_n = self.store.day_total(self.today)
        self.h_today.configure(text="%s 次" % f"{today_n:,}")
        today_counts = self.store.range_counts(self.today, self.today)
        top3 = sorted(today_counts.items(), key=lambda kv: kv[1], reverse=True)[:3]
        if top3:
            self.h_hot.configure(text="  ".join(key_name(vk) for vk, _n in top3))
            self.h_hot_sub.configure(
                text=" · ".join("%s %s 次" % (key_name(vk), f"{n:,}") for vk, n in top3))
        self.h_days.configure(text="%d 天" % self.store.active_days())
        self.heat_value.configure(text="%s" % f"{sum(self.view_counts.values()):,}")
        if self.best != prev_best or not self.rects:
            self.draw_board()
        else:
            self.update_board()
        self.draw_home()
        self.update_compact()

    def update_status(self):
        if self.hook.error:
            msg = "全局钩子未装上（错误码 %s）" % self.hook.error
        elif self.hook.kb_hook:
            msg = ("全局钩子运行中 · 键盘 / 鼠标跨应用统计 · "
                   "只计次数，不记录任何输入内容")
        else:
            msg = "全局钩子启动中…"
        self.status_label.configure(text=msg)

    # ---------------------------------------------------------- 绘制：主页键盘
    def _layout_geom(self, canvas, with_mouse=True):
        """布局几何：一个 1U 键帽永远是正方形。

        窗口尺寸本身已按缩放比例固定（见 _apply_window_size），
        所以这里只按当前可用空间算 1U 边长，保证：
        · 宽高用同一个单位 → 键帽永不变形
        · 取宽高能容纳的较小值 → 内容完整可见
        · 多出来的空间居中留白，绝不拉伸填充

        返回 (pad, gap, unit, rh, ox, oy) 或 None。
        """
        w = canvas.winfo_width()
        h = canvas.winfo_height()
        if w < 120 or h < 80:
            return None
        rows = build_layout(self.key_overrides)
        cols_u = layout_extent(rows)
        row_count = int(max(r[3] + r[5] for r in rows))
        pad, gap = 14.0, 2.0

        fit_w = (w - pad * 2) / cols_u
        fit_h = (h - pad * 2 - gap * row_count) / row_count
        unit = min(fit_w, fit_h)          # 宽高同一个单位 → 正方形键帽
        if unit < 4:
            return None
        rh = unit
        used_w = cols_u * unit
        used_h = row_count * (rh + gap)
        ox = pad + (w - pad * 2 - used_w) / 2.0     # 居中留白
        oy = pad + (h - pad * 2 - used_h) / 2.0
        return pad, gap, unit, rh, ox, oy

    def _draw_board_on(self, canvas, counts, best, with_mouse=True):
        canvas.delete("all")
        rects, texts, labels = {}, {}, {}
        items = {}             # vk -> [polygon, label, num, handle 的 id 列表]
        canvas_items = {}      # vk -> 该键当时的 (x0, y0, x1, y1)
        geom = self._layout_geom(canvas, with_mouse)
        if geom is None:
            return rects
        pad, gap, unit, rh, ox, oy = geom
        rows = build_layout(self.key_overrides)
        radius = min(7.0, rh * 0.26)
        # 字号随缩放走
        fkey = (FONT_UI, max(5, int(round(7 * self.ui_scale))))
        fnum = (FONT_MONO, max(5, int(round(9 * self.ui_scale))), "bold")
        for label, vk, x, y, wu, hu in rows:
            x0 = ox + x * unit + gap * 0.5
            x1 = ox + (x + wu) * unit - gap * 0.5
            y0 = oy + y * (rh + gap) + gap * 0.5
            y1 = oy + (y + hu) * (rh + gap) - gap * 0.5
            n = counts.get(vk, 0)
            lvl = heat_level(n, best)
            fill = HEAT_FILL[lvl]
            fg = HEAT_TEXT[lvl]
            editable = self.edit_mode and vk == self._edit_vk
            rid = canvas.create_polygon(
                rounded_pts(x0, y0, x1, y1, radius),
                fill=fill, outline=MINT if editable else BORDER,
                width=2 if editable else 1)
            lid = canvas.create_text(x0 + 5, y0 + 3, text=label, anchor="nw",
                                     font=fkey, fill=fg)
            tid = canvas.create_text(x1 - 5, y1 - 3, text=(str(n) if n else ""),
                                     anchor="se", font=fnum, fill=fg)
            ids = [rid, lid, tid]
            if self.edit_mode and rh >= 26:
                # 右下角缩放手柄小三角
                hs = min(8.0, rh * 0.16)
                hid = canvas.create_polygon(x1 - 2, y1 - 2,
                                            x1 - 2 - hs, y1 - 2,
                                            x1 - 2, y1 - 2 - hs,
                                            fill=MINT, outline=MINT)
                ids.append(hid)
            rects[vk] = rid
            texts[vk] = tid
            labels[vk] = lid
            items[vk] = ids
            canvas_items[vk] = (x0, y0, x1, y1)
        canvas._items = items
        canvas._geo = canvas_items
        canvas._geom = geom
        canvas._best = best
        canvas._mouse_items = []
        if with_mouse:
            self._draw_mouse_on(canvas, geom)
        return rects

    def _mouse_rect(self, geom):
        """算出鼠标在该画布上的矩形 (mx0, my0, mx1, my1)，供绘制与编辑命中共用。"""
        pad, gap, unit, rh, ox, oy = geom
        off = self.mouse_offset or {}
        # 默认位置：键盘中间空档（Back 右侧、导航区左侧），跨行 1~4
        slot_x0 = ox + 15.05 * unit
        slot_x1 = ox + 16.95 * unit
        slot_y0 = oy + 1 * (rh + gap) + gap
        slot_y1 = oy + 5 * (rh + gap) - gap
        avail_w = slot_x1 - slot_x0
        avail_h = slot_y1 - slot_y0
        if avail_w < 10 or avail_h < 16:
            return None
        RATIO = 0.62
        # 宽度额外增减（编辑模式拖出来的），高度按比例跟着变 → 仍是同一个体型
        widen = max(-0.5, min(2.0, float(off.get("dw", 0.0))))
        max_w = max(8.0, avail_w + widen * unit)
        mh = min(avail_h * 0.92, rh * 3.6, max_w / RATIO)
        mw = mh * RATIO
        if mh < 18:
            return None
        mx0 = slot_x0 + (avail_w - mw) / 2.0
        my0 = slot_y0 + (avail_h - mh) / 2.0
        # 位移：dx/dy 按 U 换算，允许拖到键盘任意位置
        mx0 += float(off.get("dx", 0.0)) * unit
        my0 += float(off.get("dy", 0.0)) * rh
        return (mx0, my0, mx0 + mw, my0 + mh)

    def _draw_mouse_on(self, canvas, geom=None):
        """把鼠标画出来（默认在键盘中间空档，位置/大小可被编辑模式改）。
        尺寸只由行高（rh）推导，所以和键盘一起等比缩放，宽高比恒定。"""
        if geom is None:
            geom = self._layout_geom(canvas, with_mouse=True)
        if geom is None:
            return
        rect = self._mouse_rect(geom)
        if rect is None:
            return
        mx0, my0, mx1, my1 = rect
        best = max(self.mouse_view.values()) if self.mouse_view else 0
        before = set(canvas.find_all())
        draw_mouse(canvas, mx0, my0, mx1, my1,
                   self.mouse_view, best, self.mouse_buttons)
        extra = []
        # 编辑模式给鼠标加个可拖动提示
        if self.edit_mode:
            extra.append(canvas.create_polygon(
                rounded_pts(mx0, my0, mx1, my1, (mx1 - mx0) / 2),
                fill="", outline=MINT, width=2, dash=(3, 3)))
            hs = max(7.0, min((mx1 - mx0) * 0.22, (my1 - my0) * 0.12))
            extra.append(canvas.create_polygon(
                mx1 - 1, my1 - 1, mx1 - 1 - hs, my1 - 1,
                mx1 - 1, my1 - 1 - hs, fill=MINT, outline=MINT))
        canvas._mouse_items = [i for i in canvas.find_all()
                               if i not in before and canvas.type(i) != "window"]
        canvas._mouse_rect = rect

    def draw_home(self):
        c = self.home_canvas
        today = date.today().isoformat()
        counts = self.store.range_counts(today, today)
        best = max(counts.values()) if counts else 0
        self.view_counts = counts
        self.mouse_view = self.store.mouse_counts(today, today)
        # 拖动中不要整块重画，否则会和后台上来的刷新互相打断、看起来在闪
        if self._drag is not None:
            return
        self.home_rects = self._draw_board_on(c, counts, best, with_mouse=True)

    def draw_board(self):
        self._draw_job = None
        if self.page != "统计":
            return
        if self._drag is not None:
            return
        # 与主页一致：鼠标直接嵌在键盘空档里
        self.rects = self._draw_board_on(self.canvas, self.view_counts, self.best,
                                         with_mouse=True)
        self.board_page = "统计"

    def on_canvas_resize(self, _evt=None):
        if self._draw_job is not None:
            try:
                self.root.after_cancel(self._draw_job)
            except tk.TclError:
                pass
        self._draw_job = self.root.after(70, self.draw_board)

    def update_board(self):
        if self.board_page != "统计" or not self.rects:
            self.draw_board()
            return
        c = self.canvas
        for vk, rid in self.rects.items():
            n = self.view_counts.get(vk, 0)
            lvl = heat_level(n, self.best)
            try:
                c.itemconfigure(rid, fill=HEAT_FILL[lvl], outline=BORDER)
                c.itemconfigure(self.texts[vk], text=(str(n) if n else ""),
                                fill=HEAT_TEXT[lvl])
                c.itemconfigure(self.labels[vk], fill=HEAT_TEXT[lvl])
            except tk.TclError:
                return

    # ---------------------------------------------------------- 日历热力图
    def draw_calendar_view(self):
        c = self.cal_canvas
        c.delete("all")
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 80 or h < 80:
            return
        if self.period == "日":
            # 日视图：显示当月
            y, m = self.anchor.year, self.anchor.month
        elif self.period == "月":
            y, m = self.anchor.year, self.anchor.month
        else:
            y, m = self.anchor.year, date.today().month
        totals = self.store.daily_totals("%04d-%02d-01" % (y, m),
                                         "%04d-%02d-31" % (y, m))
        draw_calendar(c, 6, 30, w - 6, h - 4, y, m, totals)
        c.create_text(6, 8, text="%d 年 %d 月" % (y, m), anchor="nw",
                      fill=TEXT_DIM, font=(FONT_UI, 8, "bold"))

    # ---------------------------------------------------------- 事件泵
    def pump(self):
        try:
            drained = 0
            while True:
                try:
                    vk = self.q.get_nowait()
                except queue.Empty:
                    break
                drained += 1
                self.pending[vk] = self.pending.get(vk, 0) + 1
                if not is_mouse(vk):
                    # 不去重：连按同一个键也占新的一格
                    self.recent.appendleft(vk)

            today = date.today().isoformat()
            if today != self.today:
                self.store.add_many(self.today, self.pending)
                self.pending = {}
                self.today = today
                drained += 1
            if self.pending:
                self.store.add_many(self.today, self.pending)
                self.pending = {}

            if drained:
                if self.page == "统计" and self.compact_win is None:
                    self.refresh_live()
                elif self.page == "主页" and self.compact_win is None:
                    self.refresh_live()
                else:
                    self.reload_counts()
                self.update_compact()
        except Exception:
            pass
        finally:
            self.root.after(200, self.pump)

    # ---------------------------------------------------------- 交互
    def key_at_xy(self, canvas, x, y, rects):
        for item in canvas.find_overlapping(x, y, x, y):
            for vk, rid in rects.items():
                if rid == item:
                    return vk
        return None

    def on_left_click(self, evt):
        vk = self.key_at_xy(self.canvas, evt.x, evt.y, self.rects)
        if vk is not None:
            self.show_key_stats(vk)

    def show_key_stats(self, vk):
        d, m, y, t = self.store.bucket_counts(vk)
        self.detail_label.configure(
            text="%s　今日 %s　本月 %s　今年 %s　总计 %s" % (
                self.hotkey_label(vk), f"{d:,}", f"{m:,}", f"{y:,}", f"{t:,}"))

    # 悬停：鼠标移到键帽上就把该键数据显示出来
    def on_hover(self, evt):
        canvas = evt.widget
        rects = self.rects if canvas is self.canvas else getattr(self, "home_rects", {})
        vk = self.key_at_xy(canvas, evt.x, evt.y, rects)
        if vk is None:
            if getattr(self, "_hover_vk", None) is not None:
                self._hover_vk = None
                self._hover_clear()
            return
        if vk == getattr(self, "_hover_vk", None):
            return
        self._hover_vk = vk
        self._hover_show(vk)

    def _hover_show(self, vk):
        d, m, y, t = self.store.bucket_counts(vk)
        rec = self.hotkey_record(vk)
        name = self.hotkey_label(vk)
        custom = ("（自定义名）" if rec and (rec.get("name") or "").strip() else "")
        self.home_detail.configure(
            text="%s%s　今日 %s　本月 %s　今年 %s　总计 %s"
                 % (name, custom, f"{d:,}", f"{m:,}", f"{y:,}", f"{t:,}"))
        if self.page == "统计":
            self.detail_label.configure(
                text="%s%s　今日 %s　本月 %s　今年 %s　总计 %s"
                     % (name, custom, f"{d:,}", f"{m:,}", f"{y:,}", f"{t:,}"))

    def _hover_clear(self):
        self.home_detail.configure(text="把鼠标移到键帽上即可看该键数据")
        if self.page == "统计":
            self.detail_label.configure(text="")

    def on_board_right_click(self, evt):
        """键帽右键：只改这个键的自定义显示名字。"""
        canvas = evt.widget
        rects = self.rects if canvas is self.canvas else getattr(self, "home_rects", {})
        vk = self.key_at_xy(canvas, evt.x, evt.y, rects)
        if vk is None:
            return
        d, m, y, t = self.store.bucket_counts(vk)
        menu = self.dark_menu()
        menu.add_command(label="%s" % key_name(vk), state="disabled")
        menu.add_command(label="今日 %s 次" % f"{d:,}", state="disabled")
        menu.add_separator()
        rec = self.hotkey_record(vk)
        menu.add_command(label="设置显示名字…", command=lambda: self.ask_hotkey_name(vk))
        if rec and (rec.get("name") or "").strip():
            menu.add_command(label="恢复默认名字（%s）" % key_name(vk),
                             command=lambda: self.clear_hotkey_name(vk))
        try:
            menu.tk_popup(evt.x_root, evt.y_root)
        finally:
            menu.grab_release()

    def ask_hotkey_name(self, vk):
        current = ""
        rec = self.hotkey_record(vk)
        if rec:
            current = rec.get("name") or ""
        name = self.prompt_text("自定义显示名字",
                                "%s 在简略窗里显示成什么？留空则用默认键名。" % key_name(vk),
                                current)
        if name is None:
            return
        self.set_hotkey_name(vk, name)

    def set_hotkey_name(self, vk, name):
        name = (name or "").strip()
        rec = self.hotkey_record(vk)
        if rec is None:
            rec = {"vk": int(vk), "name": name}
            self.hotkeys.append(rec)
        else:
            rec["name"] = name
        if not name and rec is not None:
            self.hotkeys = [h for h in self.hotkeys if h.get("name") or h.get("vk") != vk]
        self.cfg["hotkeys"] = self.hotkeys
        save_cfg(self.cfg)
        self.update_compact()
        self._hover_show(vk)

    def clear_hotkey_name(self, vk):
        self.hotkeys = [h for h in self.hotkeys if h.get("vk") != vk]
        self.cfg["hotkeys"] = self.hotkeys
        save_cfg(self.cfg)
        self.update_compact()

    def prompt_text(self, title, message, initial=""):
        dlg = TextPrompt(self.root, title, message, initial)
        return dlg.result

    def dark_menu(self):
        return tk.Menu(self.root, tearoff=0, bg=PANEL_2, fg=TEXT,
                       activebackground=ACCENT, activeforeground="#0c0e12",
                       bd=0, relief="flat", font=(FONT_UI, 9))

    def open_settings_menu(self, anchor=None, x=None, y=None):
        menu = self.dark_menu()
        self.fill_settings_menu(menu)
        if x is not None and y is not None:
            px, py = x, y
        else:
            try:
                if anchor is not None and anchor.winfo_exists() and anchor.winfo_viewable():
                    px, py = anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height()
                else:
                    px, py = self.root.winfo_pointerxy()
            except tk.TclError:
                px, py = self.root.winfo_pointerxy()
        try:
            menu.tk_popup(px, py)
        finally:
            menu.grab_release()

    def fill_settings_menu(self, menu):
        """只保留齿轮需要的少数入口（不放重复的设置项）。"""
        menu.add_command(label="打开设置", command=lambda: self.open_page("设置"))
        menu.add_command(label="导出 CSV…", command=self.on_export)
        menu.add_command(label="导入 CSV…", command=self.on_import)
        menu.add_separator()
        menu.add_command(label="隐藏到托盘", command=self.hide_window)
        menu.add_command(label="退出", command=self.quit_app)

    def open_page(self, name):
        if self.compact_win is not None:
            self.exit_compact_keep_state()
        if not self.root.winfo_viewable():
            self.root.deiconify()
        self.show_page(name)

    def exit_compact_keep_state(self):
        if self.compact_win is not None:
            try:
                self.compact_win.destroy()
            except tk.TclError:
                pass
            self.compact_win = None
        self.chips = []
        self.root.deiconify()

    def on_toggle_compact(self):
        if self.compact_win is None:
            self.enter_compact()
        else:
            self.exit_compact()

    # ---------------------------------------------------------- 缩放
    def change_ui_scale(self, delta):
        s = round(max(UI_SCALE_MIN, min(UI_SCALE_MAX, self.ui_scale + delta)), 3)
        if abs(s - self.ui_scale) < 1e-9:
            return
        self.ui_scale = s
        self.cfg["ui_scale"] = s
        save_cfg(self.cfg)
        self.sync_setting_controls()
        self.redraw_boards()

    def reset_ui_scale(self):
        self.ui_scale = 1.0
        self.cfg["ui_scale"] = 1.0
        save_cfg(self.cfg)
        self.sync_setting_controls()
        self.redraw_boards()

    def redraw_boards(self):
        """缩放 / 键位变化后，把两个页面的键盘都重画一遍。"""
        try:
            self._apply_window_size()
        except Exception:
            pass
        try:
            self.draw_home()
        except Exception:
            pass
        if self.page == "统计":
            self.draw_board()
        self.update_compact()

    # ---------------------------------------------------------- 编辑模式
    def on_toggle_edit_mode(self):
        self.edit_mode = not self.edit_mode
        self._edit_vk = None
        self._drag = None
        self.cfg["edit_mode"] = self.edit_mode
        self.sync_setting_controls()
        self.redraw_boards()
        if self.edit_mode and self.page != "主页":
            self.show_page("主页")

    def _ov(self, vk):
        return self.key_overrides.setdefault(vk, {"dx": 0.0, "dy": 0.0, "dw": 0.0})

    def _save_overrides(self):
        self.key_overrides = clean_overrides(self.key_overrides)
        self.cfg["key_overrides"] = self.key_overrides
        save_cfg(self.cfg)

    def reset_key_layout(self):
        if not self.key_overrides:
            return
        if Dialog(self._dialog_parent(), "复位键位",
                  "把所有键帽恢复成默认位置和大小？", confirm=True).result:
            self.key_overrides = {}
            self._save_overrides()
            self.redraw_boards()

    def reset_one_key(self, vk):
        if vk in self.key_overrides:
            self.key_overrides.pop(vk, None)
            self._save_overrides()
            self.redraw_boards()

    def _edit_canvas(self):
        """编辑模式只在主页的大键盘上操作。"""
        return self.home_canvas if self.page == "主页" else self.canvas

    def _hit_scale_handle(self, canvas, x, y):
        """判断是否点在某个键帽右下角的缩放手柄上。

        直接用自己的几何数据算矩形，不依赖 Canvas 命中测试 ——
        圆角边缘那块空白会 hit 失败，用 bbox 更稳。
        """
        geom = self._layout_geom(canvas, with_mouse=False)
        if geom is None:
            return None
        _pad, _gap, unit, rh, ox, oy = geom
        rows = build_layout(self.key_overrides)
        for label, vk, rx, ry, wu, hu in rows:
            x1 = ox + (rx + wu) * unit - _gap * 0.5
            y1 = oy + (ry + hu) * (rh + _gap) - _gap * 0.5
            x0 = ox + rx * unit + _gap * 0.5
            y0 = oy + ry * (rh + _gap) + _gap * 0.5
            if not (x0 <= x <= x1 and y0 <= y <= y1):
                continue
            hs = max(12.0, min((x1 - x0) * 0.35, (y1 - y0) * 0.35))
            if x >= x1 - hs and y >= y1 - hs:
                return vk
            return None
        return None

    def _edit_rects(self):
        return self.home_rects if self.page == "主页" else self.rects

    def key_at_geom(self, canvas, x, y):
        """用几何矩形找键（编辑模式用，圆角边缘也能命中）。"""
        geom = self._layout_geom(canvas, with_mouse=False)
        if geom is None:
            return None
        _pad, _gap, unit, rh, ox, oy = geom
        for label, vk, rx, ry, wu, hu in build_layout(self.key_overrides):
            x0 = ox + rx * unit + _gap * 0.5
            x1 = ox + (rx + wu) * unit - _gap * 0.5
            y0 = oy + ry * (rh + _gap) + _gap * 0.5
            y1 = oy + (ry + hu) * (rh + _gap) - _gap * 0.5
            if x0 <= x <= x1 and y0 <= y <= y1:
                return vk
        return None

    def on_edit_press(self, evt):
        if not self.edit_mode:
            return
        canvas = evt.widget
        geom = self._layout_geom(canvas, with_mouse=False)
        if geom is None:
            return
        _pad, _gap, unit, rh, _ox, _oy = geom

        # 先看是不是点中鼠标（鼠标可以移动、也可以拖宽）
        mrect = self._mouse_rect(geom)
        if mrect and self._point_in(mrect, evt.x, evt.y):
            mx0, my0, mx1, my1 = mrect
            hs = max(10.0, min((mx1 - mx0) * 0.28, (my1 - my0) * 0.16))
            mode = "msize" if (evt.x >= mx1 - hs and evt.y >= my1 - hs) else "mmove"
            self._drag = {"mode": mode, "vk": MOUSE_OBJ, "sx": evt.x, "sy": evt.y,
                          "base": dict(self.mouse_offset), "unit": unit, "rh": rh}
            self._edit_vk = MOUSE_OBJ
            return

        vk = self.key_at_geom(canvas, evt.x, evt.y)
        if vk is None:
            return
        mode = "size" if self._hit_scale_handle(canvas, evt.x, evt.y) == vk else "move"
        base = dict(self.key_overrides.get(vk) or {"dx": 0.0, "dy": 0.0, "dw": 0.0})
        self._drag = {"mode": mode, "vk": vk, "sx": evt.x, "sy": evt.y,
                      "base": base, "unit": unit, "rh": rh,
                      "last_offset": (0.0, 0.0)}
        # 选中高亮：只改描边，不重画整块画布
        prev = self._edit_vk
        self._edit_vk = vk
        if prev is not None and prev != MOUSE_OBJ and prev != vk:
            items = getattr(canvas, "_items", {}).get(prev, [])
            if items:
                try:
                    canvas.itemconfigure(items[0], outline=BORDER, width=1)
                except tk.TclError:
                    pass
        if vk != MOUSE_OBJ:
            items = getattr(canvas, "_items", {}).get(vk, [])
            if items:
                try:
                    canvas.itemconfigure(items[0], outline=MINT, width=2)
                except tk.TclError:
                    pass

    @staticmethod
    def _point_in(rect, x, y):
        return rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]

    def on_edit_motion(self, evt):
        if not self.edit_mode or self._drag is None:
            return
        canvas = evt.widget
        d = self._drag
        unit = max(d["unit"], 1e-6)
        rh = max(d["rh"], 1e-6)
        dxu = (evt.x - d["sx"]) / unit
        dyu = (evt.y - d["sy"]) / rh
        base = d["base"]
        mode = d["mode"]

        if mode in ("mmove", "msize"):
            off = self.mouse_offset
            if mode == "mmove":
                off["dx"] = max(-6.0, min(6.0, base.get("dx", 0.0) + dxu))
                off["dy"] = max(-4.0, min(4.0, base.get("dy", 0.0) + dyu))
                off["dw"] = base.get("dw", 0.0)
            else:
                off["dx"] = base.get("dx", 0.0)
                off["dy"] = base.get("dy", 0.0)
                off["dw"] = max(-0.5, min(2.0, base.get("dw", 0.0) + dxu))
            # 鼠标位置每帧都变 → 必须重画（只重画鼠标那一小块区域）
            self._redraw_mouse_only(canvas)
            return

        o = self._ov(d["vk"])
        if mode == "move":
            o["dx"] = max(MIN_DX, min(MAX_DX, base["dx"] + dxu))
            o["dy"] = max(MIN_DY, min(MAX_DY, base["dy"] + dyu))
            o["dw"] = base["dw"]
        else:
            o["dx"] = base["dx"]
            o["dy"] = base["dy"]
            o["dw"] = max(MIN_W - 1.0, min(MAX_W - 1.0, base["dw"] + dxu))
        # 只是位移：直接平移已有图元，不清空重画 → 不闪
        if mode == "move":
            self._shift_key_items(canvas, d["vk"], unit, rh, dxu, dyu)
        else:
            # 改宽度改变了形状，只能重画这一个键
            self._redraw_one_key(canvas, d["vk"])

    # ---- 增量绘制：拖动时不重绘整块画布，避免闪烁
    def _shift_key_items(self, canvas, vk, unit, rh, dxu, dyu):
        """把一个键的所有图元整体平移（相对于按下时的位置）。"""
        d = self._drag
        if d is None:
            return
        prev = d.get("last_offset", (0.0, 0.0))
        cur = (dxu, dyu)
        mdx = (cur[0] - prev[0]) * unit
        mdy = (cur[1] - prev[1]) * rh
        if abs(mdx) < 0.4 and abs(mdy) < 0.4:
            return
        items = getattr(canvas, "_items", {}).get(vk, [])
        for item in items:
            try:
                canvas.move(item, mdx, mdy)
            except tk.TclError:
                return
        d["last_offset"] = cur

    def _redraw_one_key(self, canvas, vk):
        """只重画单个键（改宽度时用）。"""
        items = getattr(canvas, "_items", {}).get(vk)
        if not items:
            self._draw_edit_canvas(canvas)
            return
        for item in items:
            try:
                canvas.delete(item)
            except tk.TclError:
                pass
        geom = self._layout_geom(canvas, with_mouse=False)
        if geom is None:
            return
        _pad, gap, unit, rh, ox, oy = geom
        rows = build_layout(self.key_overrides)
        row = [r for r in rows if r[1] == vk]
        if not row:
            return
        label, _vk, x, y, wu, hu = row[0]
        x0 = ox + x * unit + gap * 0.5
        x1 = ox + (x + wu) * unit - gap * 0.5
        y0 = oy + y * (rh + gap) + gap * 0.5
        y1 = oy + (y + hu) * (rh + gap) - gap * 0.5
        counts = self._canvas_counts(canvas)
        n = counts.get(vk, 0)
        lvl = heat_level(n, getattr(canvas, "_best", 1))
        fkey = (FONT_UI, max(5, int(round(7 * self.ui_scale))))
        fnum = (FONT_MONO, max(5, int(round(9 * self.ui_scale))), "bold")
        canvas_x = rounded_pts(x0, y0, x1, y1, min(7.0, rh * 0.26))
        rid = canvas.create_polygon(canvas_x, fill=HEAT_FILL[lvl],
                                    outline=MINT if self.edit_mode else BORDER,
                                    width=2 if self.edit_mode else 1)
        lid = canvas.create_text(x0 + 5, y0 + 3, text=label, anchor="nw",
                                 font=fkey, fill=HEAT_TEXT[lvl])
        tid = canvas.create_text(x1 - 5, y1 - 3, text=(str(n) if n else ""),
                                 anchor="se", font=fnum, fill=HEAT_TEXT[lvl])
        new_items = [rid, lid, tid]
        if self.edit_mode and rh >= 26:
            hs = min(8.0, rh * 0.16)
            new_items.append(canvas.create_polygon(
                x1 - 2, y1 - 2, x1 - 2 - hs, y1 - 2, x1 - 2, y1 - 2 - hs,
                fill=MINT, outline=MINT))
        canvas._items[vk] = new_items
        self.rects[vk] = rid
        self.texts[vk] = tid
        self.labels[vk] = lid

    def _canvas_counts(self, canvas):
        return self.view_counts

    def _redraw_mouse_only(self, canvas):
        """只重画鼠标图形，不动键盘。"""
        for item in getattr(canvas, "_mouse_items", []) or []:
            try:
                canvas.delete(item)
            except tk.TclError:
                pass
        geom = self._layout_geom(canvas, with_mouse=True)
        if geom is None:
            return
        self._draw_mouse_on(canvas, geom)

    def _draw_edit_canvas(self, canvas):
        if canvas is self.home_canvas:
            self.draw_home()
        elif canvas is self.canvas and self.page == "统计":
            self.draw_board()

    def on_edit_release(self, _evt=None):
        if self._drag is None:
            return
        was_mouse = self._drag.get("vk") == MOUSE_OBJ
        self._drag = None
        if was_mouse:
            self.mouse_offset = clean_mouse_offset(self.mouse_offset)
            self.cfg["mouse_offset"] = self.mouse_offset
            save_cfg(self.cfg)
        else:
            self._save_overrides()
        self.sync_setting_controls()
        # 松手后补一次完整重画，让计数/配色回到最新
        self.redraw_boards()

    def on_edit_double(self, evt):
        canvas = evt.widget
        geom = self._layout_geom(canvas, with_mouse=False)
        # 双击鼠标：位置和大小一起复位
        if geom is not None:
            mrect = self._mouse_rect(geom)
            if mrect and self._point_in(mrect, evt.x, evt.y):
                self.reset_mouse_offset()
                return
        vk = self.key_at_geom(canvas, evt.x, evt.y)
        if vk is None:
            vk = self.key_at_xy(canvas, evt.x, evt.y, self._edit_rects())
        if vk is not None:
            self.reset_one_key(vk)

    def reset_mouse_offset(self):
        # 复位到内置基准位置（不是归零，基准本身就是调好的样子）
        self.mouse_offset = dict(DEFAULT_CFG["mouse_offset"])
        self.cfg["mouse_offset"] = self.mouse_offset
        save_cfg(self.cfg)
        self.redraw_boards()

    def _apply_window_size(self, initial=False):
        """窗口尺寸跟随缩放比例固定下来：缩放多少，窗口就多大，且不允许手动拉伸。

        这样界面永远保持设计好的比例，不会因为拉窗口把布局挤变形。
        """
        base_w, base_h = 1240, 640
        w = int(round(base_w * self.ui_scale))
        h = int(round(base_h * self.ui_scale))
        # 防止超出屏幕可用区域
        try:
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            w = min(w, sw - 80)
            h = min(h, sh - 120)
            w = max(w, 760)
            h = max(h, 420)
        except tk.TclError:
            pass
        # 固定尺寸：最小 = 最大，用户拉不动
        try:
            self.root.minsize(w, h)
            self.root.maxsize(w, h)
            self.root.resizable(False, False)
        except tk.TclError:
            pass
        # 保留原位置，只改尺寸
        if initial and self.cfg.get("geometry"):
            try:
                self.root.geometry(self.cfg["geometry"])
                return
            except tk.TclError:
                pass
        try:
            self.root.geometry("%dx%d" % (w, h))
        except tk.TclError:
            pass

    def on_toggle_topmost(self):
        self.var_topmost = not self.var_topmost
        self.cfg["topmost"] = self.var_topmost
        save_cfg(self.cfg)
        self.apply_topmost()
        self.sync_setting_controls()
        for btn in (self.top_pin, self.pin_button):
            try:
                if btn is not None and btn.winfo_exists():
                    btn._redraw()
            except tk.TclError:
                pass

    def on_toggle_compact_from_icon(self):
        """顶栏模式按钮：普通 <-> 简略。"""
        self.on_toggle_compact()
        try:
            if self.mode_button is not None and self.mode_button.winfo_exists():
                self.mode_button._redraw()
        except tk.TclError:
            pass

    def on_toggle_mouse_buttons(self):
        self.mouse_buttons = 5 if self.mouse_buttons == 3 else 3
        self.cfg["mouse_buttons"] = self.mouse_buttons
        save_cfg(self.cfg)
        if hasattr(self, "hook"):
            self.hook.set_mouse(True, self.mouse_buttons)
        self.sync_setting_controls()
        self.refresh(force=True)

    def change_hotkey_size(self, delta):
        size = max(HOTKEY_MIN, min(HOTKEY_MAX, self.hotkey_size + delta))
        if size == self.hotkey_size:
            return
        self.hotkey_size = size
        self.cfg["hotkey_size"] = size
        save_cfg(self.cfg)
        self.rebuild_chips()
        self.sync_setting_controls()
        self.update_compact()

    def on_toggle_migrate(self):
        self.cfg["auto_migrate"] = not bool(self.cfg.get("auto_migrate", True))
        save_cfg(self.cfg)
        self.sync_setting_controls()

    def on_open_data_dir(self):
        d = resolve_data_dir(self.cfg)
        try:
            os.startfile(d)     # Windows 资源管理器
        except Exception as exc:
            Dialog(self._dialog_parent(), "打开失败", "%s\n\n%s" % (d, exc))

    def on_change_data_dir(self):
        parent = self._dialog_parent()
        cur = resolve_data_dir(self.cfg)
        picked = filedialog.askdirectory(parent=parent, title="选择数据文件夹",
                                         initialdir=cur, mustexist=False)
        if not picked:
            return
        picked = os.path.normpath(picked)
        old_dir = cur
        if os.path.abspath(picked) == os.path.abspath(old_dir):
            return
        migrate = bool(self.cfg.get("auto_migrate", True))
        if migrate:
            ok, msg = self._migrate_to(picked)
            if not ok:
                Dialog(parent, "迁移失败", msg + "\n\n未更改数据文件夹。")
                return
        self.cfg["data_dir"] = picked
        save_cfg(self.cfg)
        # 换库：关掉旧库，开新库
        try:
            self.store.close()
        except Exception:
            pass
        self.store = Store(db_path_for(self.cfg))
        self.refresh(force=True)
        self.sync_setting_controls()
        Dialog(parent, "数据文件夹已更新",
               "现在使用：\n%s\n\n%s" % (self._db_path(),
                                          ("已自动迁移旧数据。" if migrate else "未迁移旧数据。")))

    def _migrate_to(self, dst_dir):
        """迁移前先落盘，再复制文件。"""
        try:
            if self.pending:
                self.store.add_many(self.today, self.pending)
                self.pending = {}
        except Exception:
            pass
        src = resolve_data_dir(self.cfg)
        try:
            self.store.close()
        except Exception:
            pass
        ok, msg = migrate_data(src, dst_dir)
        # 无论成败都重新打开库，避免程序处于无库状态
        self.store = Store(db_path_for(self.cfg if not ok else
                                       dict(self.cfg, data_dir=dst_dir)))
        return ok, msg

    def apply_topmost(self):
        v = bool(self.var_topmost)
        try:
            self.root.attributes("-topmost", v)
        except tk.TclError:
            pass
        if self.compact_win is not None and self.compact_win.winfo_exists():
            self.compact_win.attributes("-topmost", v)

    # ---------------------------------------------------------- 托盘 / 退出
    def show_window(self):
        try:
            if self.compact_win is not None:
                self.compact_win.deiconify()
                self.compact_win.lift()
            else:
                self.root.deiconify()
                self.root.lift()
        except tk.TclError:
            pass

    def hide_window(self):
        """关闭按钮 = 只关窗口，进程留在托盘。"""
        try:
            self.cfg["geometry"] = self.root.geometry()
        except tk.TclError:
            pass
        save_cfg(self.cfg)
        self.root.withdraw()
        if self.compact_win is not None:
            try:
                self.compact_win.withdraw()
            except tk.TclError:
                pass

    def quit_app(self):
        try:
            self.cfg["geometry"] = self.root.geometry()
        except tk.TclError:
            pass
        self.cfg["pinned"] = sorted(self.cfg.get("pinned", []))
        save_cfg(self.cfg)
        try:
            if self.pending:
                self.store.add_many(self.today, self.pending)
                self.pending = {}
        except Exception:
            pass
        try:
            self.hook.stop()
        except Exception:
            pass
        try:
            self.tray.destroy()
        except Exception:
            pass
        self.store.close()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    # ---------------------------------------------------------- CSV / 数据
    def _dialog_parent(self):
        if self.compact_win is not None and self.compact_win.winfo_exists():
            return self.compact_win
        return self.root

    def on_export(self):
        parent = self._dialog_parent()
        path = filedialog.asksaveasfilename(
            parent=parent, title="导出 CSV", defaultextension=".csv",
            initialdir=resolve_data_dir(self.cfg),
            initialfile="key_stats_%s.csv" % date.today().isoformat(),
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            n = self.store.export_csv(path)
        except Exception as exc:
            Dialog(parent, "导出失败", str(exc))
            return
        Dialog(parent, "导出完成", "已导出 %d 行到\n%s" % (n, path))

    def on_import(self):
        parent = self._dialog_parent()
        path = filedialog.askopenfilename(
            parent=parent, title="导入 CSV（与现有数据累加）",
            filetypes=[("CSV 文件", "*.csv"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            n, problems = self.store.import_csv(path)
        except Exception as exc:
            Dialog(parent, "导入失败", str(exc))
            return
        self.refresh(force=True)
        msg = "已导入 %d 组数据（日期 + 按键），与现有次数累加。" % n
        if problems:
            msg += "\n\n有 %d 行无法解析，例如：\n%s" % (len(problems), "\n".join(problems))
        Dialog(parent, "导入完成", msg)

    def on_reset_today(self):
        n = self.store.day_total(self.today)
        parent = self._dialog_parent()
        if not n:
            Dialog(parent, "重置今日", "今天还没有记录。")
            return
        if Dialog(parent, "重置今日",
                  "确定清空今日（%s）的 %s 次统计？此操作不可撤销。"
                  % (self.today, f"{n:,}"), confirm=True).result:
            self.store.reset_day(self.today)
            self.refresh(force=True)

    def on_reset_all(self):
        parent = self._dialog_parent()
        if Dialog(parent, "清空全部", "确定清空全部历史统计？此操作不可撤销。",
                  confirm=True).result:
            self.store.reset_all()
            self.refresh(force=True)

    def on_help(self):
        Dialog(self._dialog_parent(), "使用说明",
               "· 全局统计：WH_KEYBOARD_LL / WH_MOUSE_LL 钩子，前台是任何程序都能计数。\n"
               "· 只记录「哪个键被按了多少次」，不记录输入内容 / 窗口标题 / 鼠标坐标。\n"
               "· 主页只看今天；统计页可选 日 / 月 / 年，左边键盘，右边总数热力图。\n"
               "· 鼠标：左键 / 右键各显示次数，中下部是侧键合计；滚轮不计数。\n"
               "· 缩放比例：键盘、鼠标、字号一起等比缩放，窗口变大只留白不变形。\n"
               "· 编辑模式：拖动键帽改位置，拖右下角小三角改宽度，双击键帽单独复位。\n"
               "· 关闭窗口只是隐藏，进程留在任务栏托盘；托盘右键「退出」才是真退出。\n"
               "· 要统计以管理员身份运行的程序的按键，本程序也需以管理员身份运行。\n"
               "· UAC 弹窗、锁屏、部分反作弊游戏抓不到，这是系统限制。")

    def on_close_legacy(self):
        self.quit_app()


WARN = "#ffb060"


# ---------------------------------------------------------------- 自检

def selftest():
    ok = True

    def check(name, cond, extra=""):
        nonlocal ok
        if not cond:
            ok = False
        print("%s %s %s" % ("PASS" if cond else "FAIL", name, extra))

    check("配列键数", len(KEYS) == len(LAYOUT), "%d 键" % len(KEYS))
    check("VK 无重复", len(KEY_BY_VK) == len(KEYS))
    check("键帽不越界", all(r[2] + r[4] <= TOTAL_U + 1e-9 for r in LAYOUT))
    check("方向键嵌在右区", VK_BY_LABEL.get("↑") is not None)
    check("Home 在小键盘上方",
          [r for r in LAYOUT if r[0] == "Home"][0][3] == 0)

    tmp = os.path.join(default_db_dir(), "_selftest.db")
    for s in ("", "-wal", "-shm"):
        try:
            os.remove(tmp + s)
        except OSError:
            pass
    st = Store(tmp)
    st.add_many("2026-11-20", {0x41: 1})
    st.add_many("2026-11-20", {0x41: 2})
    check("累加写入", st.range_counts("2026-11-20", "2026-11-20").get(0x41) == 3)
    st.add_many("2026-11-20", {0x101: 7, 0x104: 2})
    check("键盘计数不含鼠标", st.range_counts("2026-11-20", "2026-11-20").get(0x101) is None)
    check("鼠标单独统计", st.mouse_counts("2026-11-20", "2026-11-20").get(0x101) == 7)

    csv_path = os.path.join(default_db_dir(), "_selftest.csv")
    n = st.export_csv(csv_path)
    check("CSV 导出", n >= 1, "%d 行" % n)
    tmp2 = os.path.join(default_db_dir(), "_selftest2.db")
    for s in ("", "-wal", "-shm"):
        try:
            os.remove(tmp2 + s)
        except OSError:
            pass
    st2 = Store(tmp2)
    cnt, problems = st2.import_csv(csv_path)
    check("CSV 导入", cnt >= 1 and not problems, "%d 组" % cnt)
    check("CSV 往返一致",
          st2.range_counts("2026-11-20", "2026-11-20").get(0x41) == 3)
    check("鼠标名可往返", st2.mouse_counts("2026-11-20", "2026-11-20").get(0x101) == 7)

    check("五档热力", [heat_level(v, 100) for v in (0, 5, 30, 60, 90, 100)] == [0, 2, 3, 4, 5, 5])

    root = tk.Tk()
    root.geometry("1240x640")
    app = StatsApp(root, cfg=dict(DEFAULT_CFG), store=st, selftest=True)
    root.update_idletasks()
    root.update()
    app.show_page("统计")
    root.update_idletasks()
    root.update()
    app.draw_board()
    root.update()
    check("钩子已安装", bool(app.hook.kb_hook), "错误码 %s" % app.hook.error)
    check("鼠标钩子常开", bool(app.hook.ms_hook) and app.hook.mouse_on)
    check("统计页键位", len(app.rects) == len(KEYS), "%d" % len(app.rects))

    for pg in ("主页", "统计", "设置"):
        app.show_page(pg)
        root.update()
    check("三页切换", app.page == "设置")

    app.set_period("日")
    app.set_period("月")
    app.set_period("年")
    root.update()
    check("日/月/年切换", app.period == "年")

    # 无模拟模式
    check("已移除模拟模式", not hasattr(app, "simulate") and "simulate" not in app.cfg)
    check("设置不再有置顶/简略开关",
          not hasattr(app, "btn_compact") and not hasattr(app, "btn_topmost"))

    # 缩放：窗口尺寸跟随比例固定，键帽恒为正方形
    app.show_page("主页")
    root.update_idletasks()
    root.update()
    geom1 = app._layout_geom(app.home_canvas, with_mouse=False)
    check("布局几何可用", geom1 is not None)
    if geom1:
        check("键帽恒为正方形（宽=高）", abs(geom1[2] - geom1[3]) < 1e-6,
              "unit=%.2f rh=%.2f" % (geom1[2], geom1[3]))
    app._apply_window_size()
    root.update_idletasks()
    w1 = root.winfo_width()
    app.change_ui_scale(0.2)
    root.update_idletasks()
    root.update()
    w2 = root.winfo_width()
    geom2 = app._layout_geom(app.home_canvas, with_mouse=False)
    check("放大后窗口变大", w2 > w1, "%d -> %d" % (w1, w2))
    check("放大后仍是正方形",
          geom2 is not None and abs(geom2[2] - geom2[3]) < 1e-6)
    check("放大后键帽变大", geom2 and geom1 and geom2[2] > geom1[2],
          "%.2f -> %.2f" % (geom1[2] if geom1 else 0, geom2[2] if geom2 else 0))
    app.change_ui_scale(-0.4)
    root.update_idletasks()
    root.update()
    w3 = root.winfo_width()
    geom3 = app._layout_geom(app.home_canvas, with_mouse=False)
    check("缩小后窗口变小", w3 < w2, "%d -> %d" % (w2, w3))
    check("缩小后仍是正方形",
          geom3 is not None and abs(geom3[2] - geom3[3]) < 1e-6)
    check("缩小后键帽变小", geom3 and geom2 and geom3[2] < geom2[2])
    check("窗口尺寸被锁死（不可拉伸）",
          root.minsize() == root.maxsize() and root.resizable() == (False, False),
          "%s / %s" % (root.minsize(), root.maxsize()))
    app.reset_ui_scale()
    root.update_idletasks()
    root.update()
    check("缩放可重置", abs(app.ui_scale - 1.0) < 1e-9, str(app.ui_scale))

    # 鼠标位置与大小可编辑
    geom_m = app._layout_geom(app.home_canvas, with_mouse=True)
    rect0 = app._mouse_rect(geom_m)
    check("鼠标矩形可算", rect0 is not None, str(rect0))
    app.mouse_offset = {"dx": 1.5, "dy": 1.0, "dw": 0.4}
    rect1 = app._mouse_rect(app._layout_geom(app.home_canvas, with_mouse=True))
    check("鼠标位移生效",
          rect1 and rect0 and rect1[0] > rect0[0] + 1 and rect1[1] > rect0[1],
          "%s -> %s" % (rect0 and [round(v) for v in rect0],
                        rect1 and [round(v) for v in rect1]))
    check("鼠标体型等比（宽度变化时高度同比）",
          abs(((rect1[3] - rect1[1]) / (rect1[2] - rect1[0])) -
              ((rect0[3] - rect0[1]) / (rect0[2] - rect0[0]))) < 0.02,
          "%.3f vs %.3f" % ((rect1[3] - rect1[1]) / (rect1[2] - rect1[0]),
                            (rect0[3] - rect0[1]) / (rect0[2] - rect0[0])))
    app.reset_mouse_offset()
    check("鼠标位置可复位",
          app.mouse_offset == DEFAULT_CFG["mouse_offset"], str(app.mouse_offset))
    check("鼠标覆写已存盘", "mouse_offset" in app.cfg)

    # 编辑模式：位移与缩放
    app.on_toggle_edit_mode()
    root.update()
    check("编辑模式可开启", app.edit_mode)
    app.key_overrides[0x41] = {"dx": 0.5, "dy": 0.25, "dw": 0.3}
    rows = build_layout(app.key_overrides)
    row_a = [r for r in rows if r[1] == 0x41][0]
    orig_a = [r for r in LAYOUT if r[1] == 0x41][0]
    check("位移生效", abs(row_a[2] - (orig_a[2] + 0.5)) < 1e-6 and
          abs(row_a[3] - (orig_a[3] + 0.25)) < 1e-6,
          "%s vs %s" % (row_a[2:4], orig_a[2:4]))
    check("宽度缩放生效", abs(row_a[4] - (orig_a[4] + 0.3)) < 1e-6,
          "%.2f vs %.2f" % (row_a[4], orig_a[4]))
    app._save_overrides()
    check("键位覆写已存盘", app.cfg.get("key_overrides", {}).get(0x41) or
          app.cfg.get("key_overrides", {}).get("65"), str(app.cfg.get("key_overrides")))
    app.reset_one_key(0x41)
    check("单键可复位", 0x41 not in app.key_overrides)
    app.on_toggle_edit_mode()
    root.update()
    check("编辑模式可关闭", not app.edit_mode)

    # 鼠标键数
    app.on_toggle_mouse_buttons()
    root.update()
    check("切换到 3 键", app.mouse_buttons == 3 and app.hook.mouse_buttons == 3)
    app.on_toggle_mouse_buttons()
    root.update()
    check("切回 5 键", app.mouse_buttons == 5)

    # 简略窗格数 3~6
    for target in (4, 5, 6):
        app.change_hotkey_size(1)
        root.update()
        check("简略窗格数 -> %d" % target, app.hotkey_size == target, str(app.hotkey_size))
    app.change_hotkey_size(1)
    check("格数上限 6", app.hotkey_size == HOTKEY_MAX, str(app.hotkey_size))
    for _ in range(5):
        app.change_hotkey_size(-1)
    check("格数下限 3", app.hotkey_size == HOTKEY_MIN, str(app.hotkey_size))

    # 热键自定义名字
    app.set_hotkey_name(0x20, "空格键")
    check("热键名字已保存", app.hotkey_label(0x20) == "空格键")
    check("热键落进配置", any(h.get("vk") == 0x20 for h in app.cfg["hotkeys"]))
    app.clear_hotkey_name(0x20)
    check("恢复默认名字", app.hotkey_label(0x20) == "Space")

    # 重复按键占新格（不去重）
    app.recent.clear()
    for _ in range(3):
        app.recent.appendleft(0x41)
    root.update()
    app.enter_compact()
    root.update()
    app.update_compact()
    root.update()
    texts = []
    for chip in app.chips:
        parts = [chip.itemcget(i, "text") for i in chip.find_all() if chip.type(i) == "text"]
        texts.append("".join(parts))
    check("重复键占新格", texts[:3] == ["A", "A", "A"], str(texts))
    check("简略窗格子数", len(app.chips) == HOTKEY_MIN, "%d" % len(app.chips))
    app.exit_compact()
    root.update()

    # 右键只出「自定义名字」
    menu_key = app.dark_menu()
    labels_key = []
    menu_key.add_command(label="设置显示名字…")
    check("按键右键只有名字入口", "设置显示名字…" in
          [menu_key.entrycget(i, "label") for i in range(menu_key.index("end") + 1)])

    # 齿轮菜单不再重复设置项
    menu_all = app.dark_menu()
    app.fill_settings_menu(menu_all)
    labels = [menu_all.entrycget(i, "label") for i in range(menu_all.index("end") + 1)
              if menu_all.type(i) != "separator"]
    check("齿轮菜单无置顶/简略", not any("置顶" in x or "简略" in x for x in labels), str(labels))
    check("齿轮菜单含 CSV", any("CSV" in x for x in labels))
    check("齿轮菜单含退出", any("退出" in x for x in labels))

    # 数据文件夹
    check("数据文件夹可解析", os.path.isdir(resolve_data_dir(app.cfg)))
    app.on_toggle_migrate()
    check("自动迁移可关", app.cfg["auto_migrate"] is False)
    app.on_toggle_migrate()
    check("自动迁移可开", app.cfg["auto_migrate"] is True)

    # 托盘 + 关闭只隐藏
    app.hide_window()
    root.update()
    check("关闭只隐藏窗口", root.state() == "withdrawn", root.state())
    app.show_window()
    root.update()
    check("托盘可唤回", root.state() == "normal", root.state())
    check("托盘已创建", app.tray.ok)
    check("顶栏有模式切换按钮", app.mode_button is not None)

    try:
        app.hook.stop()
    except Exception:
        pass
    try:
        app.tray.destroy()
    except Exception:
        pass
    app.store.close()
    try:
        root.destroy()
    except tk.TclError:
        pass
    for name in ("_selftest.csv", "_selftest.db", "_selftest.db-wal", "_selftest.db-shm",
                 "_selftest2.db", "_selftest2.db-wal", "_selftest2.db-shm"):
        try:
            os.remove(os.path.join(default_db_dir(), name))
        except OSError:
            pass
    print("SELFTEST", "OK" if ok else "FAILED")
    return 0 if ok else 1


# ---------------------------------------------------------------- 启动

_guard_handle = None      # 必须常驻，否则互斥量被回收，单实例保护失效


def _is_pyinstaller_bootloader():
    """PyInstaller onefile 的引导进程：它只负责解包并启动真正的子进程。

    这种情况下不要做单实例检查，否则引导进程会把自己子进程当成重复实例挡掉。
    """
    try:
        # 引导进程里 sys._MEIPASS 还没就绪 / 没有 _PYI_ 相关变量
        # 最可靠的判断：onefile 引导进程的 sys.executable 指向 exe，
        # 但它自己没有 _MEIPASS 目录；真正的子进程有。
        if getattr(sys, "frozen", False) and not hasattr(sys, "_MEIPASS"):
            return True
    except Exception:
        pass
    return False


def single_instance_guard():
    """返回 True 表示本进程是唯一实例。"""
    global _guard_handle
    if _is_pyinstaller_bootloader():
        return True          # 引导进程不参与单实例判断
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL,
                                          wintypes.LPCWSTR)
        handle = kernel32.CreateMutexW(None, False, "Local\\KeyCapStats99")
        err = ctypes.get_last_error()
        if not handle:
            return True          # 建不了互斥量就放行，别把用户挡在外面
        if err == 183:           # ERROR_ALREADY_EXISTS
            return False
        _guard_handle = handle   # 存住，进程活着就一直持有
        return True
    except Exception:
        return True


def log_crash(exc_text):
    """闪退时留一份日志，方便查（pythonw / exe 都没有控制台）。"""
    try:
        path = os.path.join(default_db_dir(), "crash.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n===== %s =====\n" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            f.write(exc_text)
            f.write("\n")
    except Exception:
        pass


def log_note(text):
    """正常流程里的提示（比如已有实例），不算崩溃。"""
    try:
        path = os.path.join(default_db_dir(), "start.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n===== %s =====\n" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
            f.write(text + "\n")
    except Exception:
        pass


def main():
    if "--selftest" in sys.argv:
        return selftest()
    try:
        return _run_app()
    except SystemExit:
        raise
    except BaseException:
        import traceback
        text = traceback.format_exc()
        log_crash(text)
        # 有控制台就顺手打出来；pythonw 下只能靠 crash.log
        try:
            print(text, file=sys.stderr)
        except Exception:
            pass
        # 尝试弹一个框告诉用户，但别让弹框本身再抛异常
        try:
            r = tk.Tk()
            r.withdraw()
            last = [ln for ln in text.strip().splitlines() if ln.strip()][-1]
            Dialog(r, APP_NAME + " · 启动失败",
                   "启动时出错了，详情已写入：\n%s\n\n%s" % (
                       os.path.join(BASE_DIR, "crash.log"), last))
            r.destroy()
        except Exception:
            pass
        return 1


def _run_app():
    if not single_instance_guard():
        # 已有实例在跑：不再开第二个钩子（会重复计数），静默退出
        log_note("检测到已有实例在运行，本次启动已退出。"
                 "请点任务栏右下角托盘图标唤回窗口；要退出请用托盘右键“退出”。")
        return 0

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        log_crash("无法创建窗口：%s" % exc)
        return 1
    app = StatsApp(root)
    if app.hook.error:
        Dialog(root, APP_NAME,
               "全局键盘钩子没有装上（错误码 %s）。\n窗口还能用，但不会统计新按键。"
               % app.hook.error)
    root.mainloop()
    try:
        app.hook.stop()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())


