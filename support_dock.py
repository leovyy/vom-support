"""聊天窗边缘的透明吸附反馈，独立于悬浮球命中区域。"""

import ctypes
from ctypes import wintypes

from desktop_alpha import PassiveLayer
from floating_motion import animate, animations_enabled, ease_out
from support_visual import cue_badge, wash_placement, window_wash


CAPTIONS = {
    "check": "识别群聊…", "start": "松手开始读取", "stop": "松手停止读取",
    "timeout": "6 分钟未回复", "scam": "疑似诈骗，请核实", "ad": "疑似广告，请核实",
    "bug": "已记录待修复", "version": "版本已更新，待复核",
}


class DragHalo:
    def __init__(self, root):
        self.root = root
        self.wash = PassiveLayer()
        self.badge = PassiveLayer()
        self.rect = None
        self.point = None
        self.mode = "check"
        self.caption = CAPTIONS[self.mode]
        self.opacity = 0
        self.revision = 0
        # 答复卡仍用相同窗口包装器设置自动弹出时的不激活标志。
        self.user = ctypes.windll.user32
        self.user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user.GetAncestor.restype = wintypes.HWND
        self.user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]

    def _place(self, rect, point, mode, caption, opacity):
        left, height, edge, label = wash_placement(rect, point)
        self.wash.show(window_wash(mode, height, left), *edge, opacity=opacity)
        self.badge.show(cue_badge(mode, caption), *label, opacity=opacity)

    def _render(self, opacity):
        self.opacity = opacity
        if self.rect:
            self._place(self.rect, self.point, self.mode, self.caption, opacity)

    def draw(self, rect, mode, point=None):
        x, y, right, bottom = rect
        if right - x < 200 or bottom - y < 160:
            self.clear()
            return
        is_new = rect != self.rect
        self.rect, self.mode, self.caption = rect, mode, CAPTIONS[mode]
        self.point = point or self.point or ((right + x) // 2, (bottom + y) // 2)
        if is_new:
            self.revision += 1
            revision = self.revision
            # 在同一侧从少量光线展开，鼠标移动时仍沿原来的光幕平滑跟随。
            animate(self.root, 170 if animations_enabled() else 0,
                    lambda t: self._render(round(82 + 173 * ease_out(t))), lambda: revision == self.revision)
        else:
            self._render(self.opacity)

    def follow(self, point):
        if self.rect and abs(point[0] - self.point[0]) + abs(point[1] - self.point[1]) >= 3:
            self.point = point
            self._render(self.opacity)

    def clear(self):
        if self.rect is None:
            return
        self.revision += 1
        revision = self.revision
        rect, point, mode, caption, opacity = self.rect, self.point, self.mode, self.caption, self.opacity
        self.rect = None

        def fade(progress):
            if progress < 1:
                self._place(rect, point, mode, caption, round(opacity * (1 - ease_out(progress))))
            else:
                self.wash.hide()
                self.badge.hide()

        animate(self.root, 130 if animations_enabled() else 0, fade, lambda: revision == self.revision)

    def flash(self, rect, mode):
        # 从仍可见的预览直接换成完成提示，保留位置和光幕，不插入一次清屏。
        if self.rect != rect:
            self.draw(rect, mode)
        if not self.rect:
            return
        self.revision += 1
        revision = self.revision
        self.mode = mode
        self.caption = "已开始读取" if mode == "start" else "已停止读取"
        self._render(255)
        self.root.after(380, lambda: self.clear() if revision == self.revision else None)

    def alert(self, rect, mode, caption=None, seconds=6):
        """不同提醒使用不同边缘色；脉冲两下后自动收回，不阻塞客服操作。"""
        if mode not in CAPTIONS:
            mode = "check"
        if self.rect != rect or self.mode != mode:
            self.draw(rect, mode)
        if not self.rect:
            return
        self.revision += 1
        revision = self.revision
        self.mode = mode
        self.caption = caption or CAPTIONS[mode]
        # 先亮起，再用两次呼吸脉冲把注意力拉到窗口边缘。
        for step, opacity in enumerate((255, 120, 238, 132, 210)):
            self.root.after(step * 220, lambda value=opacity: self._render(value)
                            if revision == self.revision else None)
        self.root.after(max(1500, seconds * 1000),
                        lambda: self.clear() if revision == self.revision else None)

    def close(self):
        self.revision += 1
        self.rect = None
        self.wash.close()
        self.badge.close()
