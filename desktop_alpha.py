"""仅为助手自己的 Windows 窗口提交逐像素透明层。"""

import ctypes
from ctypes import wintypes as w
import os

from PIL import Image


class BitmapHeader(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("width", w.LONG), ("height", w.LONG),
                ("planes", w.WORD), ("bits", w.WORD), ("compression", w.DWORD),
                ("image_size", w.DWORD), ("x_ppm", w.LONG), ("y_ppm", w.LONG),
                ("colors", w.DWORD), ("important", w.DWORD)]


class PixelBlend(ctypes.Structure):
    _fields_ = [("operation", w.BYTE), ("flags", w.BYTE), ("opacity", w.BYTE), ("format", w.BYTE)]


def _api(library, name, result, *parameters):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = parameters
    return function


user = ctypes.WinDLL("user32", use_last_error=True)
gdi = ctypes.WinDLL("gdi32", use_last_error=True)
VOID = ctypes.c_void_p
LAYERED = 0x80000
_ancestor = _api(user, "GetAncestor", w.HWND, w.HWND, w.UINT)
_pid = _api(user, "GetWindowThreadProcessId", w.DWORD, w.HWND, ctypes.POINTER(w.DWORD))
_get_style = _api(user, "GetWindowLongW", w.LONG, w.HWND, ctypes.c_int)
_set_style = _api(user, "SetWindowLongW", w.LONG, w.HWND, ctypes.c_int, w.LONG)
_update = _api(user, "UpdateLayeredWindow", w.BOOL, w.HWND, w.HDC, ctypes.POINTER(w.POINT),
               ctypes.POINTER(w.SIZE), w.HDC, ctypes.POINTER(w.POINT), w.DWORD, ctypes.POINTER(PixelBlend), w.DWORD)
_new_window = _api(user, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, VOID)
_show = _api(user, "ShowWindow", w.BOOL, w.HWND, ctypes.c_int)
_set_window_pos = _api(user, "SetWindowPos", w.BOOL, w.HWND, w.HWND, ctypes.c_int, ctypes.c_int,
                       ctypes.c_int, ctypes.c_int, w.UINT)
_destroy = _api(user, "DestroyWindow", w.BOOL, w.HWND)
_new_dc = _api(gdi, "CreateCompatibleDC", w.HDC, w.HDC)
_new_bitmap = _api(gdi, "CreateDIBSection", w.HBITMAP, w.HDC, ctypes.POINTER(BitmapHeader), w.UINT,
                   ctypes.POINTER(VOID), w.HANDLE, w.DWORD)
_select = _api(gdi, "SelectObject", w.HANDLE, w.HDC, w.HANDLE)
_free_bitmap = _api(gdi, "DeleteObject", w.BOOL, w.HANDLE)
_free_dc = _api(gdi, "DeleteDC", w.BOOL, w.HDC)


def premultiplied_bgra(image):
    red, green, blue, alpha = image.convert("RGBA").convert("RGBa").split()
    return Image.merge("RGBA", (blue, green, red, alpha)).tobytes()


class AlphaSurface:
    def __init__(self):
        self.dc = self.bitmap = self.previous = self.window = None
        self.bits = VOID()
        self.size = None

    def close(self):
        if self.bitmap:
            _select(self.dc, self.previous)
            _free_bitmap(self.bitmap)
        if self.dc:
            _free_dc(self.dc)
        self.dc = self.bitmap = self.previous = self.size = None

    def _resize(self, size):
        if self.size == size:
            return True
        self.close()
        self.dc = _new_dc(None)
        if not self.dc:
            return False
        width, height = size
        header = BitmapHeader(ctypes.sizeof(BitmapHeader), width, -height, 1, 32, 0, width * height * 4)
        self.bitmap = _new_bitmap(self.dc, ctypes.byref(header), 0, ctypes.byref(self.bits), None, 0)
        if not self.bitmap:
            self.close()
            return False
        self.previous = _select(self.dc, self.bitmap)
        self.size = size
        return True

    def apply(self, hwnd, image, position=None, opacity=255):
        if self.window != hwnd:
            owner = w.DWORD()
            _pid(hwnd, ctypes.byref(owner))
            if owner.value != os.getpid():
                return False
            self.window = hwnd
        if not self._resize(image.size):
            return False
        color = premultiplied_bgra(image)
        ctypes.memmove(self.bits, color, len(color))
        location = ctypes.byref(w.POINT(*position)) if position is not None else None
        return bool(_update(hwnd, None, location, ctypes.byref(w.SIZE(*image.size)), self.dc,
                            ctypes.byref(w.POINT()), 0, ctypes.byref(PixelBlend(0, 0, opacity, 1)), 2))


class FloatingAlpha:
    """Tk 继续处理拖拽输入，Windows 只接管助手球的透明像素。"""

    def __init__(self, root, fallback_color):
        self.root, self.fallback_color = root, fallback_color
        self.surface = AlphaSurface()
        self.hwnd = None
        self.working = True

    def show(self, image):
        if not self.working:
            return False
        hwnd = _ancestor(self.root.winfo_id(), 2)
        if hwnd != self.hwnd:
            # Tk 原来的颜色键与逐像素合成不能共存；换渲染方式时只重置自己的图层标志。
            style = _get_style(hwnd, -20)
            _set_style(hwnd, -20, style & ~LAYERED)
            _set_style(hwnd, -20, style | LAYERED)
            # WS_EX_LAYERED 在窗口已显示后切换时，必须让窗口重新计算框架，
            # 否则 UpdateLayeredWindow 会返回成功但屏幕仍是透明/空白。
            _set_window_pos(hwnd, w.HWND(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0020)
            self.hwnd = hwnd
        if self.surface.apply(hwnd, image):
            return True
        self.working = False
        self.root.wm_attributes("-transparentcolor", self.fallback_color)
        return False


class PassiveLayer:
    """光幕与短提示是穿透鼠标的小窗口，尺寸不随整个聊天窗扩大。"""

    def __init__(self):
        self.hwnd = _new_window(LAYERED | 0x080000A8, "Static", "客服光幕", 0x80000000,
                                0, 0, 1, 1, None, None, None, None)
        self.surface = AlphaSurface()
        self.visible = False

    def show(self, image, x, y, opacity=255):
        if not self.hwnd or not self.surface.apply(self.hwnd, image, (x, y), opacity):
            return False
        if not self.visible:
            _show(self.hwnd, 4)
            self.visible = True
        return True

    def hide(self):
        if self.visible:
            _show(self.hwnd, 0)
            self.visible = False

    def close(self):
        self.surface.close()
        if self.hwnd:
            _destroy(self.hwnd)
            self.hwnd = None
