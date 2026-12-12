"""列出模型，按当前输入验证账户、推理或 MCP 草稿回填。"""

from dataclasses import dataclass
import json
import os
from queue import Empty, Queue
import subprocess
import tempfile
from threading import Thread
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
import urllib.request
from uuid import uuid4
from pathlib import Path

from model_settings import validate_settings
from support_harness import agent_worker, codex_command, codex_environment, codex_executable, get_json, put_json


@dataclass(frozen=True)
class ConnectionResult:
    message: str
    models: tuple[str, ...] = ()
    default: str = ""


class ConnectionFailure(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # 地址需要由用户确认，模型目录查询不会把密钥转交给跳转目标。
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def provider_error(code):
    hints = {"400": "接口拒绝此请求，请核对 API 地址、模型 ID 和接口类型。豆包方舟的模型 ID 通常填推理接入点 ep-...。",
             "401": "认证失败，请核对 API 密钥或 Codex 登录状态。豆包方舟请使用方舟控制台的 API Key。",
             "402": "服务商拒绝计费请求，请检查账户余额。",
             "403": "账户没有此模型或接口的权限。",
             "404": "此接口或模型不存在，请核对 API 根地址和模型 ID。豆包方舟的接入点 ID 通常以 ep- 开头。",
             "429": "服务商限制了调用频率或额度，请检查账户用量。",
             "timeout": "连接超时，请检查网络后重试。",
             "response": "模型已返回响应，但未返回预期的测试内容。"}
    if code in hints:
        return hints[code]
    if code and code.startswith("5"):
        return "模型服务暂时无法完成请求，请稍后重试。"
    return "未收到有效模型响应，请核对网络、API 地址和模型 ID。"


def api_catalog(settings):
    url = settings.url.rstrip("/") + "/models"
    headers = {"Accept": "application/json"}
    if settings.key:
        headers["Authorization"] = "Bearer " + settings.key
    handlers = [NoRedirect()]
    if urlsplit(url).hostname in ("localhost", "127.0.0.1", "::1"):
        handlers.append(urllib.request.ProxyHandler({}))
    try:
        with urllib.request.build_opener(*handlers).open(urllib.request.Request(url, headers=headers), timeout=12) as response:
            result = json.loads(response.read(2_000_000))
    except HTTPError as error:
        if error.code in (404, 405, 501):
            raise ConnectionFailure("此地址未提供模型列表，可手动填写模型 ID 后验证连接。") from None
        if 300 <= error.code < 400:
            raise ConnectionFailure("API 地址发生跳转，请填写服务商提供的最终 API 根地址。") from None
        raise ConnectionFailure(provider_error(str(error.code))) from None
    except (URLError, TimeoutError):
        raise ConnectionFailure("读取模型失败，请检查 API 地址和网络连接。") from None
    if not isinstance(result, dict) or not isinstance(result.get("data"), list):
        raise ConnectionFailure("服务返回的模型列表格式不兼容，可手动填写模型 ID 后验证连接。")
    models = tuple(dict.fromkeys(row["id"] for row in result["data"] if isinstance(row, dict)
                                 and isinstance(row.get("id"), str) and row["id"].strip()))
    return ConnectionResult(f"读取到 {len(models)} 个模型，请选择要使用的模型。" if models else
                            "此接口返回空模型列表，可手动填写模型 ID。", models)


def codex_catalog(executable, settings, env, directory, include_models):
    # 单独的 stdio 会话只读取账户类型与模型目录，原始账户响应不展示、不落盘。
    command = [executable, "app-server", "--listen", "stdio://", "-c", "features.apps=false"]
    with subprocess.Popen(command, cwd=directory, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW) as process:
        incoming = Queue()
        deadline = monotonic() + 16

        def read():
            for line in process.stdout:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict) and "id" in item:
                    incoming.put(item)
            incoming.put(None)

        Thread(target=read, name="codex-catalog-pipe", daemon=True).start()

        def send(value):
            process.stdin.write((json.dumps(value) + "\n").encode())
            process.stdin.flush()

        def request(identifier, method, params):
            send(dict(id=identifier, method=method, params=params))
            while True:
                try:
                    response = incoming.get(timeout=max(0, deadline - monotonic()))
                except Empty:
                    raise ConnectionFailure("读取 Codex 状态超时，请检查本机 Codex 和网络连接。") from None
                if response is None:
                    raise ConnectionFailure("本机 Codex 未能启动模型目录服务，请更新或重新打开 Codex。")
                if response["id"] == identifier:
                    if isinstance(response.get("result"), dict):
                        return response["result"]
                    raise ConnectionFailure("Codex 未能返回账户或模型信息，请检查登录后重试。")

        try:
            request(1, "initialize", {"clientInfo": {"name": "vom_support", "title": "魔之谷客服助手", "version": "1.0.3"}})
            send({"method": "initialized"})
            if settings.mode == "codex":
                account = request(2, "account/read", {"refreshToken": False}).get("account") or {}
                if account.get("type") != "chatgpt":
                    raise ConnectionFailure("本机 Codex 尚未使用 ChatGPT 账号登录。请在 Codex 登录后重试。")
            if not include_models:
                return ConnectionResult("已检测到 Codex 登录。")
            models = {}
            default = ""
            cursor = None
            for identifier in range(3, 13):
                result = request(identifier, "model/list", {"limit": 100, "includeHidden": False, "cursor": cursor})
                for row in result.get("data", []):
                    name = row.get("model") or row.get("id")
                    if isinstance(name, str) and name and not row.get("hidden") and "text" in row.get("inputModalities", ["text"]):
                        models[name] = True
                        if row.get("isDefault"):
                            default = name
                cursor = result.get("nextCursor")
                if not cursor:
                    break
            message = f"读取到 {len(models)} 个 Codex 模型。" + (f"目录默认模型为 {default}。" if default else "")
            message += "请选择并验证连接。"
            return ConnectionResult(message, tuple(models), default)
        finally:
            if process.poll() is None:
                process.terminate()


def api_probe(settings, runtime, directory, env):
    node, worker = agent_worker(runtime, env)
    if not node or not worker.is_file():
        raise ConnectionFailure("本机内嵌 Agent 组件缺失，请检查客服助手安装。")
    result = run_command([node, str(worker), "--probe-model"], directory, env, 32)
    receipt = json.loads(result.stdout) if result.stdout and result.returncode == 0 else {}
    if not receipt.get("ok"):
        raise ConnectionFailure(provider_error(receipt.get("code")))
    return ConnectionResult(f"模型 {settings.model} 已成功回复测试消息。")


def run_command(command, directory, env, timeout):
    return subprocess.run(command, cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)


def codex_probe(executable, settings, env, directory):
    marker = "VOM_OK_" + uuid4().hex[:8]
    if settings.mode == "mcp":
        put_json(directory / "question.json", {"question": marker, "operatorQuestion": marker})
        command = codex_command(executable, settings.codex_model, directory, ("support_get_question", "support_complete"))
        prompt = "这是连接测试。调用 support_get_question 读出 question 字段，调用 support_complete 用 reply 原样回填该字段。kind 用 reply，note 用空字符串，sources 用空数组。只使用这两个工具。"
    else:
        codex_catalog(executable, settings, env, directory, include_models=False)
        command = codex_command(executable, settings.codex_model)
        prompt = f"Connection test. Reply with exactly {marker}. Do not use tools."
    output = directory / "last-message.txt"
    result = run_command([*command, "--output-last-message", str(output), prompt], directory, env, 65)
    if settings.mode == "mcp":
        draft = directory / "draft.json"
        if result.returncode == 0 and draft.is_file() and get_json(draft).get("reply", "").strip() == marker:
            return ConnectionResult("MCP 已成功读取测试问题并回填草稿。")
    elif result.returncode == 0 and output.is_file() and marker in output.read_text(encoding="utf-8"):
        return ConnectionResult(f"{settings.codex_model or 'Codex 账户默认模型'} 已成功回复测试消息。")
    # 只匹配状态，不把子进程响应、凭据、网址或账户信息原样展示。
    diagnostic = result.stderr.decode(errors="replace").casefold()
    for code in ("401", "403", "404", "429"):
        if f"status {code}" in diagnostic or f"{code} " in diagnostic:
            raise ConnectionFailure(provider_error(code))
    if settings.mode == "mcp":
        raise ConnectionFailure("MCP 未能回填测试草稿，请检查本机 Codex 会话和模型可用性。")
    raise ConnectionFailure("Codex 未能完成测试回复，请检查账号、网络和所选模型。")


def check_connection(settings, runtime, list_models=False):
    try:
        validate_settings(settings, require_model=not list_models)
    except ValueError as error:
        raise ConnectionFailure(str(error)) from None
    if settings.mode == "api" and list_models:
        return api_catalog(settings)
    if settings.mode == "none":
        raise ConnectionFailure("当前为人工处理模式，无需连接模型。")
    env = {**os.environ, **settings.environment()}
    try:
        with tempfile.TemporaryDirectory(prefix="connection-", dir=runtime) as path:
            directory = Path(path)
            if settings.mode == "api":
                return api_probe(settings, runtime, directory, env)
            executable = codex_executable()
            if not executable:
                raise ConnectionFailure("未找到 Codex CLI，请先安装并打开 Codex。")
            codex_environment(env, settings.mode, runtime)
            if list_models:
                return codex_catalog(executable, settings, env, directory, include_models=True)
            return codex_probe(executable, settings, env, directory)
    except subprocess.TimeoutExpired:
        raise ConnectionFailure("验证超时，请检查网络连接或模型可用性后重试。") from None
    except OSError:
        raise ConnectionFailure("无法启动本机模型组件，请检查安装和本机目录权限。") from None
