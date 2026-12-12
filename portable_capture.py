"""公开版的只读窗口采集与离线中文 OCR。"""

import ctypes as c
from ctypes import wintypes as w
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from time import monotonic

import numpy as np
from PIL import Image


def bind(dll, name, result, *args):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = args
    return function


class ChatScreen:
    def __init__(self, title):
        self.title = title
        self.u, self.gdi, self.kernel = (c.WinDLL(name, use_last_error=True) for name in ("user32", "gdi32", "kernel32"))
        self.dwm = c.WinDLL("dwmapi")
        self.sessions = OrderedDict()
        self.capture_retry = 0.0
        bind(self.u, "GetWindowTextW", c.c_int, w.HWND, w.LPWSTR, c.c_int)
        bind(self.u, "GetWindowThreadProcessId", w.DWORD, w.HWND, c.POINTER(w.DWORD))
        for name in ("IsWindowVisible", "IsIconic", "IsHungAppWindow"):
            bind(self.u, name, w.BOOL, w.HWND)
        bind(self.u, "GetDpiForWindow", w.UINT, w.HWND)
        bind(self.u, "GetClientRect", w.BOOL, w.HWND, c.POINTER(w.RECT))
        bind(self.u, "GetWindowRect", w.BOOL, w.HWND, c.POINTER(w.RECT))
        bind(self.u, "ClientToScreen", w.BOOL, w.HWND, c.POINTER(w.POINT))
        bind(self.u, "GetWindow", w.HWND, w.HWND, w.UINT)
        bind(self.dwm, "DwmGetWindowAttribute", c.c_long, w.HWND, w.DWORD, c.c_void_p, w.DWORD)
        bind(self.u, "PrintWindow", w.BOOL, w.HWND, w.HDC, w.UINT)
        bind(self.u, "GetDC", w.HDC, w.HWND)
        bind(self.u, "ReleaseDC", c.c_int, w.HWND, w.HDC)
        bind(self.gdi, "CreateCompatibleDC", w.HDC, w.HDC)
        bind(self.gdi, "CreateDIBSection", w.HBITMAP, w.HDC, c.c_void_p, w.UINT, c.POINTER(c.c_void_p), w.HANDLE, w.DWORD)
        bind(self.gdi, "SelectObject", w.HANDLE, w.HDC, w.HANDLE)
        bind(self.gdi, "DeleteObject", w.BOOL, w.HANDLE)
        bind(self.gdi, "DeleteDC", w.BOOL, w.HDC)
        bind(self.kernel, "OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        bind(self.kernel, "CloseHandle", w.BOOL, w.HANDLE)
        bind(self.kernel, "QueryFullProcessImageNameW", w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD))

    def _identity(self, hwnd, titles):
        caption = c.create_unicode_buffer(512)
        if not self.u.IsWindowVisible(hwnd) or not self.u.GetWindowTextW(hwnd, caption, len(caption)) or caption.value not in titles:
            return None
        # 主窗口搜索浮窗也可能叫“微信”，查找原群时排除这个附属窗口。
        if caption.value in ("微信", "WeChat", "Weixin") and self.u.GetWindow(hwnd, 4):
            return None
        pid = w.DWORD()
        self.u.GetWindowThreadProcessId(hwnd, c.byref(pid))
        process = self.kernel.OpenProcess(0x1000, False, pid.value)
        if not process:
            return None
        try:
            program = c.create_unicode_buffer(1024)
            size = w.DWORD(len(program))
            # 只按进程映像及准确会话名识别目标，其他窗口即使标题相同也不读取。
            if self.kernel.QueryFullProcessImageNameW(process, 0, program, c.byref(size)):
                if Path(program.value).name.lower() in {"wechat.exe", "weixin.exe"}:
                    return pid.value
        finally:
            self.kernel.CloseHandle(process)
        return None

    def _candidates(self, titles, title_match=None):
        callback = c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        enum = bind(self.u, "EnumWindows", w.BOOL, callback, w.LPARAM)
        matches = []

        @callback
        def collect(hwnd, _):
            exact = titles
            if title_match is not None:
                caption = c.create_unicode_buffer(512)
                if not self.u.GetWindowTextW(hwnd, caption, len(caption)) or not title_match(caption.value):
                    return True
                exact = (caption.value,)
            if pid := self._identity(hwnd, exact):
                matches.append((hwnd, pid))
            return True

        enum(collect, 0)
        return matches

    def eligible(self, hwnd):
        cloaked = w.DWORD()
        self.dwm.DwmGetWindowAttribute(hwnd, 14, c.byref(cloaked), c.sizeof(cloaked))
        return self.u.IsWindowVisible(hwnd) and not self.u.IsIconic(hwnd) and not cloaked.value

    def drop_capture(self, hwnd):
        session = self.sessions.pop(hwnd, None)
        if session:
            session.close()

    def keep_captures(self, handles):
        for hwnd in tuple(self.sessions):
            if hwnd not in handles:
                self.drop_capture(hwnd)

    def capture(self, hwnd, width, height, retain=True):
        if not self.eligible(hwnd):
            self.drop_capture(hwnd)
            raise RuntimeError("群窗口已最小化或隐藏 · 保留绑定，窗口恢复后自动读取")
        if self.u.IsHungAppWindow(hwnd):
            self.drop_capture(hwnd)
            raise RuntimeError("微信窗口暂未响应 · 保留绑定，响应恢复后自动读取")
        # 图形捕获读取已绑定窗口本身。其它窗口挡住微信时，桌面上的遮挡像素不会进入 OCR。
        wgc = graphics_capture()
        opening = hwnd not in self.sessions
        if wgc is not None and (hwnd in self.sessions or monotonic() >= self.capture_retry):
            try:
                if opening:
                    if len(self.sessions) >= 6:
                        self.drop_capture(next(iter(self.sessions)))
                    self.sessions[hwnd] = wgc.Capturer(hwnd, cursor=False, border=True)
                self.sessions.move_to_end(hwnd)
                pixels = self.sessions[hwnd].grab(timeout=1 if opening else .3, format="rgb")
                return usable_frame(self.client_image(hwnd, Image.fromarray(pixels), width, height))
            except (wgc.WGCaptureError, OSError, RuntimeError):
                self.drop_capture(hwnd)
                # 不在每次轮询重复启动一个系统暂不可用的会话，旧 Windows 仍有 GDI 截图路径。
                self.capture_retry = monotonic() + 8
            finally:
                # 拖拽预览和恢复候选只取一帧，确认绑定后才维持捕获会话。
                if opening and not retain:
                    self.drop_capture(hwnd)
        return usable_frame(self._snapshot(hwnd, width, height))

    def client_image(self, hwnd, image, width, height):
        origin = w.POINT()
        if self.u.ClientToScreen(hwnd, c.byref(origin)):
            bounds = w.RECT()
            # WGC 返回整个窗口。按 DWM 可见边框和客户区坐标裁切，以保持原有气泡坐标。
            for extended in (True, False):
                success = (self.dwm.DwmGetWindowAttribute(hwnd, 9, c.byref(bounds), c.sizeof(bounds)) == 0
                           if extended else self.u.GetWindowRect(hwnd, c.byref(bounds)))
                if not success or (bounds.right - bounds.left, bounds.bottom - bounds.top) != image.size:
                    continue
                x, y = origin.x - bounds.left, origin.y - bounds.top
                if 0 <= x <= image.width - width and 0 <= y <= image.height - height:
                    return image.crop((x, y, x + width, y + height))
        if image.size == (width, height):
            return image
        raise RuntimeError("正在等微信窗口画面尺寸更新")

    def _snapshot(self, hwnd, width, height):
        import struct

        if self.u.IsHungAppWindow(hwnd):
            raise RuntimeError("等待微信窗口恢复响应")
        screen = self.u.GetDC(None)
        ctx = self.gdi.CreateCompatibleDC(screen)
        bits = c.c_void_p()
        # 自顶向下的 32 位客户区位图只在内存中存在；不读取进程内存或操作输入。
        header = c.create_string_buffer(struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, 0, 0, 0, 0, 0))
        bitmap = self.gdi.CreateDIBSection(screen, header, 0, c.byref(bits), None, 0)
        previous = self.gdi.SelectObject(ctx, bitmap) if ctx and bitmap else None
        try:
            if not previous or not self.u.PrintWindow(hwnd, ctx, 3):
                raise RuntimeError("微信窗口暂时无法截图")
            return Image.frombytes("RGB", (width, height), c.string_at(bits, width * height * 4), "raw", "BGRX")
        finally:
            if previous:
                self.gdi.SelectObject(ctx, previous)
            if bitmap:
                self.gdi.DeleteObject(bitmap)
            if ctx:
                self.gdi.DeleteDC(ctx)
            if screen:
                self.u.ReleaseDC(None, screen)


@lru_cache(maxsize=1)
def graphics_capture():
    try:
        import wgcapture
        return wgcapture if wgcapture.is_supported() else None
    except (ImportError, OSError):
        return None


def usable_frame(image):
    # 黑屏或纯色回执不代表群里没有消息，保留原时间线并等待可读画面。
    if all(maximum - minimum < 8 for minimum, maximum in image.getextrema()):
        raise RuntimeError("微信暂未提供可读画面 · 保留绑定，画面恢复后自动读取")
    return image


def geometry(image):
    # 分栏窗口用会话列表与右侧聊天区之间最长的垂直分界线定位消息区。
    pixels = np.asarray(image.convert("L"), dtype=np.int16)
    middle = pixels[92:image.height - 118]
    start, end = 210, min(550, image.width - 385)
    if end <= start or not middle.size:
        raise RuntimeError("请打开独立的微信群聊天窗口")
    edges = np.mean(np.abs(middle[:, start:end] - middle[:, start - 1:end - 1]), axis=0)
    return 0, 33, 0, start + int(np.argmax(edges))


@lru_cache(maxsize=1)
def engine():
    from importlib.util import find_spec
    from rapidocr import EngineType, LangDet, LangRec, ModelType, OCRVersion, RapidOCR

    weights = Path(find_spec("rapidocr").origin).parent / "models"
    if not all((weights / name).is_file() for name in ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx")):
        raise RuntimeError("发布包缺少离线 OCR 权重")
    return RapidOCR(params={
        "Global.use_cls": False, "Global.log_level": "error",
        "EngineConfig.onnxruntime.intra_op_num_threads": 2, "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        "Det.engine_type": EngineType.ONNXRUNTIME, "Det.lang_type": LangDet.CH,
        "Det.ocr_version": OCRVersion.PPOCRV6, "Det.model_type": ModelType.SMALL,
        "Det.model_path": str(weights / "PP-OCRv6_det_small.onnx"),
        "Rec.engine_type": EngineType.ONNXRUNTIME, "Rec.lang_type": LangRec.CH,
        "Rec.ocr_version": OCRVersion.PPOCRV6, "Rec.model_type": ModelType.SMALL,
        "Rec.model_path": str(weights / "PP-OCRv6_rec_small.onnx"),
    })


def recognize_lines(image):
    result = engine()(np.asarray(image.convert("RGB"))[:, :, ::-1].copy())
    boxes = result.boxes if result.boxes is not None else ()
    return [(text, (int(box[:, 0].min()), int(box[:, 1].min()), int(box[:, 0].max()), int(box[:, 1].max())))
            for text, box in zip(result.txts or (), boxes)]


def recognize_nickname(image):
    # 昵称截框是一行文字，直接走发布包识别器并保留置信度供身份确认。
    result = engine()(np.asarray(image.convert("RGB"))[:, :, ::-1].copy(), use_det=False, use_cls=False, use_rec=True)
    if not result.txts or result.scores is None or len(result.scores) != 1:
        return "", 0.0
    return result.txts[0], float(result.scores[0])
