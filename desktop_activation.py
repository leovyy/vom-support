"""让现有客服悬浮球从快捷方式唤回到当前屏幕。"""

import ctypes
from ctypes import wintypes as w
import os

from desktop_alpha import _api, _ancestor, user


class MonitorInfo(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("bounds", w.RECT), ("work", w.RECT), ("flags", w.DWORD)]


kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_open = _api(kernel, "OpenEventW", w.HANDLE, w.DWORD, w.BOOL, w.LPCWSTR)
_wait = _api(kernel, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD)
_set = _api(kernel, "SetEvent", w.BOOL, w.HANDLE)
_close = _api(kernel, "CloseHandle", w.BOOL, w.HANDLE)
_cursor = _api(user, "GetCursorPos", w.BOOL, ctypes.POINTER(w.POINT))
_monitor = _api(user, "MonitorFromPoint", w.HANDLE, w.POINT, w.DWORD)
_info = _api(user, "GetMonitorInfoW", w.BOOL, w.HANDLE, ctypes.POINTER(MonitorInfo))
_visible = _api(user, "IsWindowVisible", w.BOOL, w.HWND)
_position = _api(user, "SetWindowPos", w.BOOL, w.HWND, w.HWND, ctypes.c_int, ctypes.c_int,
                 ctypes.c_int, ctypes.c_int, w.UINT)


def show_ball(root, ball):
    # 鼠标只用于选择显示器，不接管焦点。窗口落点避开任务栏和屏幕边缘。
    pointer = w.POINT()
    _cursor(ctypes.byref(pointer))
    area = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
    if not _info(_monitor(pointer, 2), ctypes.byref(area)):
        return False
    if root.state() != "normal":
        root.deiconify()
    root.update_idletasks()
    hwnd = _ancestor(root.winfo_id(), 2)
    x = max(area.work.left, area.work.right - root.winfo_width() - 28)
    y = min(area.work.top + 128, max(area.work.top, area.work.bottom - root.winfo_height()))
    # 重新提交透明图层，兼容窗口撤回或显示器切换后的重绘。
    ball.presented_orb = None
    ball.base_ball()
    return bool(_position(hwnd, -1, x, y, 0, 0, 0x0051) and _visible(hwnd))


def watch_activation(root, ball):
    name = os.environ.get("VOM_FLOAT_ACTIVATION")
    reply = os.environ.get("VOM_FLOAT_ACTIVATION_ACK")
    ready = _open(0x100000, False, name) if name else None
    displayed = _open(0x0002, False, reply) if reply else None
    if not ready or not displayed:
        for handle in (ready, displayed):
            if handle:
                _close(handle)
        return

    def poll():
        # 正在拖动时保留请求，等松手后再移动球。
        if not ball.press and _wait(ready, 0) == 0 and show_ball(root, ball):
            _set(displayed)
            ball.record("activation_revealed")
        root.after(120, poll)

    def cleanup(event):
        if event.widget is root:
            _close(ready)
            _close(displayed)

    root.bind("<Destroy>", cleanup, add="+")
    root.after_idle(lambda: show_ball(root, ball) if not ball.press else None)
    root.after(120, poll)
