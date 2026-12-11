"""悬浮球和消息卡的短程动效，沿用系统的动画设置。"""

import ctypes
from ctypes import wintypes
import time
import tkinter as tk

from PIL import Image


def keyed_sprite(source, size):
    """让颜色键窗口的边缘保持全透明或全不透明。"""
    rgba = source.convert("RGBA").resize(size, Image.Resampling.LANCZOS)
    # Tk 会把半透明像素先混到底色上，混出的洋红边缘不再等于 Windows 颜色键。
    rgba.putalpha(rgba.getchannel("A").point(lambda alpha: 255 if alpha >= 145 else 0))
    return rgba


def dock_cue(width, height, x, y):
    """两段边光定位到最近侧，提示贴着球并避开窗口标题。"""
    edge = 8 if x <= width / 2 else width - 8
    center = min(max(y, 78), height - 59)
    label_width = 126
    label_x = x + 42 if width - x >= label_width + 53 else x - label_width - 42
    label_x = max(14, min(width - label_width - 14, label_x))
    label_y = min(max(y - 14, 64), height - 42)
    return edge, center, label_x, label_y, label_width


def animations_enabled():
    enabled = wintypes.BOOL()
    ok = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    return bool(ok and enabled.value)


def ease_out(progress):
    return 1 - (1 - progress) ** 3


def animate(owner, duration, draw, valid=lambda: True):
    if duration <= 0:
        draw(1)
        return
    start = time.monotonic()

    def frame():
        if not valid():
            return
        progress = min(1, (time.monotonic() - start) * 1000 / duration)
        try:
            draw(progress)
            if progress < 1:
                owner.after(16, frame)
        except tk.TclError:
            # 动效期间关闭消息卡或退出客服时，旧窗口不再继续接收刷新。
            return

    frame()
