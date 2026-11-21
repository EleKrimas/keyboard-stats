# -*- coding: utf-8 -*-
"""生成 exe 图标：跟托盘一致的蓝鲸小图。"""
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)

from PIL import Image, ImageDraw

from key_stats import _whale_pixel


def make(size):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    px = img.load()
    scale = size / 32.0
    for y in range(size):
        for x in range(size):
            if _whale_pixel(x / scale, y / scale, 32):
                # 蓝鲸配色：#7dd3fc 亮蓝，肚子略深
                t = y / float(size)
                r = int(0x6a + (0x9d - 0x6a) * t)
                g = int(0xc8 + (0xdd - 0xc8) * t)
                b = int(0xf0 + (0xfc - 0xf0) * t)
                px[x, y] = (r, g, b, 255)
    return img


sizes = [16, 24, 32, 48, 64, 128, 256]
imgs = [make(s) for s in sizes]
out = os.path.join(BASE, "whale.ico")
imgs[-1].save(out, format="ICO", sizes=[(s, s) for s in sizes])
print("saved", out, os.path.getsize(out))
