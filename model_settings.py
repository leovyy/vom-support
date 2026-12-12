"""应用内模型设置，Windows 本机使用 DPAPI 保存 API 密钥。"""

import base64
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from urllib.parse import urlsplit


@dataclass(frozen=True)
class ModelSettings:
    mode: str = "api"
    url: str = "https://ark.cn-beijing.volces.com/api/v3"
    model: str = ""
    key: str = field(default="", repr=False)
    codex_model: str = ""

    def environment(self):
        return dict(VOM_SUPPORT_HARNESS=self.mode, VOM_AGENT_API_URL=self.url,
                    VOM_AGENT_MODEL=self.model, VOM_AGENT_API_KEY=self.key, VOM_CODEX_MODEL=self.codex_model)

    def connection(self):
        # 比较本轮实际参与连接的字段，切换模式时保留各自的模型选择。
        return (self.mode, self.url, self.model, self.key) if self.mode == "api" else (self.mode, self.codex_model)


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
        return ModelSettings(value["mode"], value.get("url", ""), value.get("model", ""),
                             protect(value.get("key", ""), decrypt=True), value.get("codexModel", ""))
    return ModelSettings(os.environ.get("VOM_SUPPORT_HARNESS", "api"),
                         os.environ.get("VOM_AGENT_API_URL", "https://ark.cn-beijing.volces.com/api/v3"),
                         os.environ.get("VOM_AGENT_MODEL", os.environ.get("DEEPSEEK_MODEL", "")),
                         os.environ.get("VOM_AGENT_API_KEY", os.environ.get("DEEPSEEK_API_KEY", "")),
                         os.environ.get("VOM_CODEX_MODEL", ""))


def validate_settings(settings, require_model=True):
    if settings.mode not in ("api", "codex", "mcp", "none"):
        raise ValueError("请选择模型 API、Codex 登录账号、MCP 回填或仅提示。")
    if settings.mode == "api":
        base = urlsplit(settings.url)
        local = base.hostname in ("127.0.0.1", "localhost", "::1")
        if not base.hostname or base.username or base.password or base.query or base.fragment or not (
            base.scheme == "https" or local and base.scheme == "http"
        ):
            raise ValueError("请填模型接口的 HTTPS 根地址，本机服务可用 HTTP。")
        if not local and not settings.key:
            raise ValueError("请填写服务商提供的 API 密钥。")
        if require_model and not settings.model:
            raise ValueError("请选择或填写模型 ID。")


def apply_settings(settings, persist=False):
    if persist:
        validate_settings(settings)
        destination = runtime_path() / "model-settings.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        fresh = destination.with_suffix(".tmp")
        fresh.write_text(json.dumps(dict(mode=settings.mode, url=settings.url, model=settings.model,
            key=protect(settings.key), codexModel=settings.codex_model), ensure_ascii=False), encoding="utf-8")
        fresh.replace(destination)
    os.environ.update(settings.environment())
