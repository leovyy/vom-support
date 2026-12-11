"""应用内模型设置，Windows 本机使用 DPAPI 保存 API 密钥。"""

import base64
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
from urllib.parse import urlsplit


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def protect(value, decrypt=False):
    if not value:
        return ""
    original = base64.b64decode(value) if decrypt else value.encode()
    payload = (ctypes.c_ubyte * len(original)).from_buffer_copy(original)
    source, destination = Blob(len(original), payload), Blob()
    crypt = ctypes.windll.crypt32
    transform = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    args = (ctypes.byref(source), None, None, None, None, 1, ctypes.byref(destination))
    if not transform(*args):
        raise OSError("Windows 无法解密本机模型密钥。" if decrypt else "Windows 无法保存本机模型密钥。")
    try:
        data = ctypes.string_at(destination.data, destination.size)
        return data.decode() if decrypt else base64.b64encode(data).decode("ascii")
    finally:
        local_free = ctypes.windll.kernel32.LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free(destination.data)


def runtime_path():
    return Path(os.environ.get("VOM_FLOAT_RUNTIME") or Path(__file__).resolve().parents[2] / ".build/vom-support/floating")


def read_settings():
    path = runtime_path() / "model-settings.json"
    if path.is_file():
        value = json.loads(path.read_text(encoding="utf-8"))
        return value["mode"], value.get("url", ""), value.get("model", ""), protect(value.get("key", ""), decrypt=True)
    return (os.environ.get("VOM_SUPPORT_HARNESS", "api"),
            os.environ.get("VOM_AGENT_API_URL", "https://api.deepseek.com"),
            os.environ.get("VOM_AGENT_MODEL", os.environ.get("DEEPSEEK_MODEL", "")),
            os.environ.get("VOM_AGENT_API_KEY", os.environ.get("DEEPSEEK_API_KEY", "")))


def apply_settings(values, persist=False):
    mode, url, model, key = values
    if mode not in ("api", "codex", "mcp", "none"):
        raise ValueError("请选择模型 API、Codex 登录账号、MCP 回填或仅提示。")
    if mode == "api" and persist:
        base = urlsplit(url)
        local = base.hostname in ("127.0.0.1", "localhost", "::1")
        if not base.hostname or base.username or base.password or base.query or base.fragment or not (
            base.scheme == "https" or local and base.scheme == "http"
        ):
            raise ValueError("请填模型接口的 HTTPS 根地址，本机服务可用 HTTP。")
        if not model or (not local and not key):
            raise ValueError("请填写模型 ID 和 API 密钥。")
    if persist:
        destination = runtime_path() / "model-settings.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        fresh = destination.with_suffix(".tmp")
        fresh.write_text(json.dumps(dict(mode=mode, url=url, model=model, key=protect(key)), ensure_ascii=False),
                         encoding="utf-8")
        fresh.replace(destination)
    os.environ.update(VOM_SUPPORT_HARNESS=mode, VOM_AGENT_API_URL=url, VOM_AGENT_MODEL=model, VOM_AGENT_API_KEY=key)
