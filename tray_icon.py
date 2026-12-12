"""Windows 任务栏托盘图标：显示/隐藏悬浮球、打开面板、模型设置和退出。"""

import ctypes
from ctypes import wintypes as w
import os
from pathlib import Path
from queue import Empty, Queue
import tkinter as tk

from PIL import Image


WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
PM_REMOVE = 0x0001
IDI_APPLICATION = 32512


class GUID(ctypes.Structure):
    _fields_ = [("Data1", w.DWORD), ("Data2", w.WORD), ("Data3", w.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", w.DWORD),
        ("hWnd", w.HWND),
        ("uID", w.UINT),
        ("uFlags", w.UINT),
        ("uCallbackMessage", w.UINT),
        ("hIcon", w.HICON),
        ("szTip", w.WCHAR * 128),
        ("dwState", w.DWORD),
        ("dwStateMask", w.DWORD),
        ("szInfo", w.WCHAR * 256),
        ("uTimeoutOrVersion", w.UINT),
        ("szInfoTitle", w.WCHAR * 64),
        ("dwInfoFlags", w.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", w.HICON),
    ]


class NOTIFYICONIDENTIFIER(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("guidItem", GUID)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", w.HINSTANCE), ("hIcon", w.HICON), ("hCursor", w.HANDLE),
                ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR),
                ("lpszClassName", w.LPCWSTR)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", w.HWND), ("message", w.UINT), ("wParam", w.WPARAM),
                ("lParam", w.LPARAM), ("time", w.DWORD), ("pt", w.POINT)]


user = ctypes.WinDLL("user32", use_last_error=True)
shell = ctypes.WinDLL("shell32", use_last_error=True)
kernel = ctypes.WinDLL("kernel32", use_last_error=True)

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)

_register_class = user.RegisterClassW
_register_class.argtypes = [ctypes.POINTER(WNDCLASSW)]
_register_class.restype = w.ATOM
_create_window = user.CreateWindowExW
_create_window.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int, ctypes.c_int,
                           ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
_create_window.restype = w.HWND
_def_window_proc = user.DefWindowProcW
_def_window_proc.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
_def_window_proc.restype = ctypes.c_ssize_t
_destroy_window = user.DestroyWindow
_destroy_window.argtypes = [w.HWND]
_destroy_window.restype = w.BOOL
_peek_message = user.PeekMessageW
_peek_message.argtypes = [ctypes.POINTER(MSG), w.HWND, w.UINT, w.UINT, w.UINT]
_peek_message.restype = w.BOOL
_load_image = user.LoadImageW
_load_image.argtypes = [w.HINSTANCE, w.LPCWSTR, w.UINT, ctypes.c_int, ctypes.c_int, w.UINT]
_load_image.restype = w.HANDLE
_load_icon = user.LoadIconW
_load_icon.argtypes = [w.HINSTANCE, w.LPCWSTR]
_load_icon.restype = w.HICON
_destroy_icon = user.DestroyIcon
_destroy_icon.argtypes = [w.HICON]
_destroy_icon.restype = w.BOOL
_get_module = kernel.GetModuleHandleW
_get_module.argtypes = [w.LPCWSTR]
_get_module.restype = w.HINSTANCE

_shell_notify = shell.Shell_NotifyIconW
_shell_notify.argtypes = [w.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
_shell_notify.restype = w.BOOL
_shell_rect = shell.Shell_NotifyIconGetRect
_shell_rect.argtypes = [ctypes.POINTER(NOTIFYICONIDENTIFIER), ctypes.POINTER(w.RECT)]
_shell_rect.restype = ctypes.c_long


class TrayIcon:
    """一个隐藏窗口接收托盘消息，Tk 轮询后执行菜单命令。"""

    def __init__(self, root, source_icon, runtime, on_show, on_hide, on_toggle,
                 on_open, on_settings, on_exit, on_chat=None, on_updates=None):
        self.root = root
        self.runtime = Path(runtime)
        self.on_show, self.on_hide, self.on_toggle = on_show, on_hide, on_toggle
        self.on_open, self.on_settings, self.on_exit = on_open, on_settings, on_exit
        self.on_chat, self.on_updates = on_chat, on_updates
        self.closed = False
        self.added = False
        self.hwnd = None
        self.hicon = None
        self.menu = None
        self._click_after = None
        self._events = Queue()
        self._wndproc_ref = WNDPROC(self._window_proc)
        try:
            self._create_window()
            self.hicon = self._load_icon(source_icon)
            self._add_icon()
            self.root.after(80, self._poll)
            self.root.after(1500, self._verify)
        except Exception as error:
            self._log(f"托盘初始化失败：{error}")
            self.close()

    def _window_proc(self, hwnd, message, wparam, lparam):
        if message == WM_TRAY:
            # Tk 的消息泵可能先于 after 轮询把托盘消息派发到这里，先入队再处理。
            self._events.put(int(lparam) & 0xFFFF)
            return 0
        return _def_window_proc(hwnd, message, wparam, lparam)

    def _create_window(self):
        instance = _get_module(None)
        name = "VoMSupportTrayWindow"
        wc = WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(self._wndproc_ref, ctypes.c_void_p)
        wc.hInstance = instance
        wc.lpszClassName = name
        atom = _register_class(ctypes.byref(wc))
        if not atom and ctypes.get_last_error() not in (0, 1410):
            raise OSError(f"RegisterClassW 失败：{ctypes.get_last_error()}")
        # 隐藏的顶层窗口：不进任务栏，但能稳定接收 Shell_NotifyIcon 消息。
        self.hwnd = _create_window(0, name, "VoMSupportTray", 0x80000000,
                                   0, 0, 0, 0, None, None, instance, None)
        if not self.hwnd:
            raise OSError(f"CreateWindowExW 失败：{ctypes.get_last_error()}")

    def _load_icon(self, source):
        source = Path(source)
        target = self.runtime / "tray.ico"
        try:
            if not target.is_file() or target.stat().st_mtime < source.stat().st_mtime:
                image = Image.open(source).convert("RGBA")
                image.save(target, format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64)])
            handle = _load_image(None, str(target), IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            if handle:
                return handle
        except OSError:
            pass
        return _load_icon(None, w.LPCWSTR(IDI_APPLICATION))

    def _data(self):
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = self.hwnd
        data.uID = 1
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage = WM_TRAY
        data.hIcon = self.hicon
        data.szTip = "魔之谷客服助手 · 双击打开"
        return data

    def _add_icon(self):
        if _shell_notify(NIM_ADD, ctypes.byref(self._data())):
            self.added = True
            return
        # 资源管理器启动较慢时重试一次。
        self.root.after(1200, self._retry_add)

    def _retry_add(self):
        if not self.closed and not self.added and _shell_notify(NIM_ADD, ctypes.byref(self._data())):
            self.added = True

    def _verify(self):
        if self.closed or not self.added:
            return
        identifier = NOTIFYICONIDENTIFIER(ctypes.sizeof(NOTIFYICONIDENTIFIER), self.hwnd, 1, GUID())
        area = w.RECT()
        result = _shell_rect(ctypes.byref(identifier), ctypes.byref(area))
        self._log(f"托盘图标已注册，GetRect=0x{result & 0xFFFFFFFF:08X} "
                  f"{area.left},{area.top},{area.right},{area.bottom}")

    def notify(self, title: str, message: str):
        """弹一个托盘气泡；失败不影响主流程。"""
        if self.closed or not self.added:
            return
        try:
            data = self._data()
            data.uFlags |= NIF_INFO
            data.szInfoTitle = title[:63]
            data.szInfo = message[:255]
            data.dwInfoFlags = 0x00000001
            _shell_notify(NIM_MODIFY, ctypes.byref(data))
        except Exception as error:
            self._log(f"托盘提示失败：{error}")

    def _poll(self):
        if self.closed:
            return
        try:
            while True:
                self._dispatch(self._events.get_nowait())
        except Empty:
            pass
        try:
            message = MSG()
            while _peek_message(ctypes.byref(message), self.hwnd, WM_TRAY, WM_TRAY, PM_REMOVE):
                self._dispatch(int(message.lParam) & 0xFFFF)
        except Exception as error:
            self._log(f"托盘消息处理失败：{error}")
        if not self.closed:
            self.root.after(80, self._poll)

    def _dispatch(self, event):
        if event == WM_LBUTTONDBLCLK:
            if self._click_after:
                self.root.after_cancel(self._click_after)
                self._click_after = None
            self.on_open()
            return
        if event == WM_LBUTTONUP:
            if self._click_after:
                self.root.after_cancel(self._click_after)
            self._click_after = self.root.after(240, self._single_click)
            return
        if event in (WM_RBUTTONUP, WM_CONTEXTMENU):
            if self._click_after:
                self.root.after_cancel(self._click_after)
                self._click_after = None
            self._show_menu()

    def _single_click(self):
        self._click_after = None
        if not self.closed:
            self.on_toggle()

    def _show_menu(self):
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="显示悬浮球", command=self.on_show)
        menu.add_command(label="隐藏悬浮球", command=self.on_hide)
        menu.add_separator()
        menu.add_command(label="打开客服面板", command=self.on_open)
        if self.on_chat:
            menu.add_command(label="AI 工作对话…", command=self.on_chat)
        if self.on_updates:
            menu.add_command(label="Agent 更新候选…", command=self.on_updates)
        menu.add_command(label="模型连接…", command=self.on_settings)
        menu.add_separator()
        menu.add_command(label="退出魔之谷客服", command=self.on_exit)
        self.menu = menu
        try:
            menu.tk_popup(self.root.winfo_pointerx(), self.root.winfo_pointery())
        finally:
            menu.grab_release()

    def _log(self, text):
        try:
            self.runtime.mkdir(parents=True, exist_ok=True)
            path = self.runtime / "tray.log"
            with path.open("a", encoding="utf-8") as stream:
                stream.write(text + "\n")
        except OSError:
            pass

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.added:
            try:
                _shell_notify(NIM_DELETE, ctypes.byref(self._data()))
            except Exception:
                pass
            self.added = False
        if self.hicon:
            _destroy_icon(self.hicon)
            self.hicon = None
        if self.hwnd:
            _destroy_window(self.hwnd)
            self.hwnd = None
