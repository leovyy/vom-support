"""和当前模型 API 直接对话的工作窗口，支持多轮、流式输出和思考过程。"""

from __future__ import annotations

import json
import queue
import re
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk
import urllib.error
import urllib.request

from model_settings import ModelSettings, read_settings


SYSTEM_PROMPT = (
    "你是《魔之谷》项目的工作助手，服务客服、开发和内容运营。"
    "先理解用户目标，再给可以直接执行的结论或步骤；涉及项目事实时以给定证据为准，"
    "没有证据就明确写“待核实”，不要编造版本、数值、来源或承诺；"
    "不要把“没搜到某个词”当成“项目没有这个设定”，先用同义词和记录页复核。"
    "回答用中文，必要时分点；代码或配置给最小可改片段。"
)

STOP_WORDS = {
    "请问", "怎么", "如何", "可以", "这个", "那个", "一下", "帮我", "需要", "现在",
    "什么", "为什么", "是不是", "有没有", "能不能", "麻烦", "谢谢", "老师", "客服",
}
SPLIT_WORDS = re.compile(r"(?:是|吗|呢|啊|呀|吧|的|了|怎么|如何|哪里|上哪|有没有|能不能|可以|请问|多少|几个)")
SYNONYMS = {
    "毕业": ("毕业装备", "职业毕业", "装备图鉴", "EquipmentShowcase"),
    "顶级套": ("五件套", "280", "380"),
    "活跃": ("Active", "Activity"),
    "药瓶": ("药水", "potion"),
    "洞": ("孔", "socket"),
}


def _terms(text: str, limit: int = 8) -> list[str]:
    cleaned = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9_]+", " ", text or "")
    result = []
    for chunk in cleaned.split():
        parts = [part.strip() for part in SPLIT_WORDS.split(chunk)]
        for part in parts:
            if len(part) < 2 or part in STOP_WORDS or part in result:
                continue
            result.append(part[:24])
        if chunk not in STOP_WORDS and chunk not in result and len(chunk) <= 24:
            result.append(chunk)
    for key, extra in SYNONYMS.items():
        if key in (text or ""):
            for word in extra:
                if word not in result:
                    result.append(word)
    return result[:limit]


def _post(endpoint: str, token: str, route: str, payload: dict, timeout: float = 25) -> object:
    request = urllib.request.Request(
        endpoint.rstrip("/") + route,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-Desktop-Key": token},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return json.load(response)


def research_context(endpoint: str, token: str, question: str) -> str:
    """在本地项目里做一轮只读检索，给对话补充可回查的证据。"""
    terms = _terms(question)
    if not terms:
        return ""
    # 版本记录单独查一轮：服务端/配置的排序权重更高，混在一起会把 docs 挤掉。
    queries = (
        [{"scope": "records", "terms": terms, "preferFiles": ["docs/功能更新记录"]}],
        [{"scope": "server", "terms": terms},
         {"scope": "config", "terms": terms},
         {"scope": "client", "terms": terms}],
    )
    rows = []
    for steps in queries:
        try:
            found = _post(endpoint, token, "/desktop/research",
                          {"title": "对话检索", "steps": steps}, timeout=25)
        except (OSError, ValueError, urllib.error.URLError):
            continue
        if isinstance(found, list):
            rows.extend(found[:3])
    if not rows:
        return ""
    lines = ["【本轮项目检索结果，引用时保留标题；未覆盖的内容标待核实】"]
    if "毕业" in (question or ""):
        lines.append("回答规则：出现“毕业装备/职业毕业/装备图鉴”的记录就是毕业装问题的依据，"
                     "不要因为原文没有“毕业装”三个字就回答“没有这个设定”。")
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip()
        excerpt = str(row.get("excerpt") or "").strip().replace("\n", " ")
        if not title or title in seen:
            continue
        seen.add(title)
        lines.append(f"- {title}：{excerpt[:420]}")
        if len(seen) >= 6:
            break
    return "\n".join(lines) if len(lines) > 1 else ""


def _friendly_error(error: Exception) -> str:
    if isinstance(error, urllib.error.HTTPError):
        try:
            body = error.read().decode("utf-8", "replace")
        except OSError:
            body = ""
        detail = body[:500]
        if error.code == 400:
            return f"请求被 API 拒绝（400）。请检查模型名和参数。\n{detail}"
        if error.code == 401:
            return "API 密钥无效或已过期，请在“模型连接”里重新填写。"
        if error.code == 402:
            return "API 账户余额不足，请充值后重试。"
        if error.code == 404:
            return "接口地址或模型 ID 不存在，请核对根地址和模型名。"
        if error.code == 429:
            return "请求过于频繁或额度用尽，请稍后重试。"
        return f"API 返回 {error.code}。\n{detail}"
    if isinstance(error, urllib.error.URLError):
        return f"连接不上 API：{error.reason}"
    if isinstance(error, TimeoutError):
        return "请求超时，请检查网络或换一个模型。"
    return str(error) or error.__class__.__name__


def stream_chat(settings: ModelSettings, model: str, messages: list[dict], stop: threading.Event,
                on_reasoning, on_content, on_done, on_error) -> None:
    """读取 OpenAI 兼容接口的 SSE 流；DeepSeek 的 reasoning_content 单独回调。"""
    base = settings.url.rstrip("/")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    thinking_model = bool(re.search(r"reason|pro|r1|thinking|o[1-9]", model, re.I))
    body = json.dumps({
        "model": model,
        "messages": messages,
        "stream": True,
        "temperature": 0.7,
        "max_tokens": 65536 if thinking_model else 8192,
    }, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer " + settings.key,
        "Accept": "text/event-stream",
    })
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    reasoning, content = [], []
    try:
        with opener.open(request, timeout=600) as response:
            for raw in response:
                if stop.is_set():
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    payload = json.loads(data)
                except ValueError:
                    continue
                if isinstance(payload, dict) and payload.get("error"):
                    raise ValueError(str(payload["error"])[:500])
                choices = payload.get("choices") if isinstance(payload, dict) else None
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                think = delta.get("reasoning_content") or delta.get("reasoning") or ""
                text = delta.get("content") or ""
                if think:
                    reasoning.append(str(think))
                    on_reasoning(str(think))
                if text:
                    content.append(str(text))
                    on_content(str(text))
        on_done("".join(content), "".join(reasoning), stop.is_set())
    except Exception as error:  # noqa: BLE001 - 线程里必须把错误交回界面
        on_error(_friendly_error(error))


class ChatPanel:
    """一个不依赖豆包客户端的本地工作对话窗口。"""

    def __init__(self, parent: tk.Misc, runtime: Path, endpoint: str, token: str,
                 on_settings=None):
        self.runtime = Path(runtime)
        self.endpoint = endpoint
        self.token = token
        self.on_settings = on_settings
        self.events: queue.Queue = queue.Queue()
        self.history: list[dict] = []
        self.streaming = False
        self.stop_event = threading.Event()
        self.reasoning_buf = ""
        self.content_buf = ""
        self.assistant_started = False
        self.session_id = datetime.now().strftime("%Y%m%d-%H%M%S")

        self.win = tk.Toplevel(parent)
        self.win.title("魔之谷 · AI 工作对话")
        self.win.geometry("920x720")
        self.win.minsize(720, 560)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._load_settings()
        self.win.after(60, self._poll)
        self.input.focus_set()

    # ---------- 界面 ----------
    def _build(self):
        outer = ttk.Frame(self.win, padding=10)
        outer.pack(fill="both", expand=True)

        top = ttk.Frame(outer)
        top.pack(fill="x", pady=(0, 8))
        ttk.Label(top, text="AI 工作对话", font=("Microsoft YaHei UI", 12, "bold")).pack(side="left")
        ttk.Label(top, text="模型").pack(side="left", padx=(16, 4))
        self.model = ttk.Combobox(top, width=24, state="normal")
        self.model.pack(side="left")
        self.model.bind("<<ComboboxSelected>>", lambda _e: self._model_changed())
        self.settings_button = ttk.Button(top, text="模型连接…", command=self._open_settings)
        self.settings_button.pack(side="right")
        ttk.Button(top, text="新对话", command=self.new_chat).pack(side="right", padx=(0, 6))
        ttk.Button(top, text="继续上次", command=self.load_latest).pack(side="right", padx=(0, 6))

        self.status = ttk.Label(outer, text="就绪", foreground="#52635b")
        self.status.pack(fill="x", pady=(0, 6))

        body = ttk.PanedWindow(outer, orient="vertical")
        body.pack(fill="both", expand=True)

        chat_frame = ttk.Frame(body)
        self.chat = tk.Text(chat_frame, wrap="word", state="disabled", padx=10, pady=8,
                            font=("Microsoft YaHei UI", 10), background="#fbfcfa",
                            relief="flat", borderwidth=0)
        scroll = ttk.Scrollbar(chat_frame, orient="vertical", command=self.chat.yview)
        self.chat.configure(yscrollcommand=scroll.set)
        self.chat.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        body.add(chat_frame, weight=4)
        self.chat.tag_configure("user", foreground="#1f5f8b", font=("Microsoft YaHei UI", 10, "bold"))
        self.chat.tag_configure("assistant", foreground="#1b1b1b", spacing1=4, spacing3=4)
        self.chat.tag_configure("meta", foreground="#7b8a82", font=("Microsoft YaHei UI", 9))
        self.chat.tag_configure("error", foreground="#a23b32", font=("Microsoft YaHei UI", 10))

        self.reasoning_frame = ttk.LabelFrame(body, text="思考过程（可折叠）", padding=(6, 4))
        self.reasoning = tk.Text(self.reasoning_frame, height=7, wrap="word", state="disabled",
                                 font=("Microsoft YaHei UI", 9), background="#f4f6f3",
                                 foreground="#54635a", relief="flat")
        rscroll = ttk.Scrollbar(self.reasoning_frame, orient="vertical", command=self.reasoning.yview)
        self.reasoning.configure(yscrollcommand=rscroll.set)
        self.reasoning.pack(side="left", fill="both", expand=True)
        rscroll.pack(side="right", fill="y")
        self.reasoning_visible = False
        body.add(self.reasoning_frame, weight=2)
        body.forget(self.reasoning_frame)

        input_frame = ttk.Frame(outer)
        input_frame.pack(fill="x", pady=(8, 0))
        self.input = tk.Text(input_frame, height=4, wrap="word", font=("Microsoft YaHei UI", 10),
                             relief="solid", borderwidth=1)
        self.input.pack(side="left", fill="both", expand=True)
        self.input.bind("<Control-Return>", lambda _e: (self.send(), "break")[1])
        buttons = ttk.Frame(input_frame)
        buttons.pack(side="right", fill="y", padx=(8, 0))
        self.send_button = ttk.Button(buttons, text="发送", command=self.send)
        self.send_button.pack(fill="x")
        self.stop_button = ttk.Button(buttons, text="停止", command=self.stop, state="disabled")
        self.stop_button.pack(fill="x", pady=(6, 0))
        self.research = tk.BooleanVar(value=True)
        ttk.Checkbutton(buttons, text="查项目", variable=self.research).pack(anchor="w", pady=(8, 0))
        ttk.Label(outer, text="Enter 换行，Ctrl+Enter 发送。思考过程只在本机显示，不会写入客服台账。",
                  foreground="#7b8a82").pack(fill="x", pady=(5, 0))

    def _load_settings(self):
        try:
            settings = read_settings()
        except (OSError, ValueError, KeyError) as error:
            self._append("error", f"读取模型设置失败：{error}\n")
            self.status.configure(text="模型设置不可用")
            return
        self.settings = settings
        saved = settings.model.strip()
        default = saved if saved else "deepseek-v4-pro"
        if saved in ("", "deepseek-flash"):
            default = "deepseek-v4-pro"
        self.model.configure(values=tuple(dict.fromkeys(
            item for item in (default, saved, "deepseek-v4-pro", "deepseek-flash") if item)))
        self.model.set(default)
        if settings.mode != "api" or not settings.key:
            self.status.configure(text="当前不是 API 模式或未保存密钥，请点“模型连接…”")
            self._append("meta", "提示：这个窗口需要“内嵌 Agent · 模型 API”模式。\n\n")
        else:
            self.status.configure(text=f"已连接 {settings.url} · {default}")

    def _model_changed(self):
        self.status.configure(text=f"本窗口使用 {self.model.get().strip()}；不会改动客服草稿模型。")

    def _open_settings(self):
        if self.on_settings:
            self.on_settings()

    # ---------- 文本 ----------
    def _append(self, tag: str, text: str):
        self.chat.configure(state="normal")
        self.chat.insert("end", text, tag)
        self.chat.see("end")
        self.chat.configure(state="disabled")

    def _start_assistant(self):
        if not self.assistant_started:
            self._append("assistant", "助手\n")
            self.assistant_started = True

    def _show_reasoning(self):
        if not self.reasoning_visible:
            self.reasoning_visible = True
            try:
                self.reasoning_frame.pack(fill="both", expand=True, pady=(6, 0))
            except tk.TclError:
                pass

    def _append_reasoning(self, text: str):
        if not text:
            return
        self.reasoning_buf += text
        self._show_reasoning()
        self.reasoning.configure(state="normal")
        self.reasoning.insert("end", text)
        self.reasoning.see("end")
        self.reasoning.configure(state="disabled")

    def _append_content(self, text: str):
        if not text:
            return
        self._start_assistant()
        self.content_buf += text
        self.chat.configure(state="normal")
        self.chat.insert("end", text, "assistant")
        self.chat.see("end")
        self.chat.configure(state="disabled")

    # ---------- 对话 ----------
    def send(self):
        if self.streaming:
            return
        text = self.input.get("1.0", "end").strip()
        if not text:
            return
        if not getattr(self, "settings", None) or self.settings.mode != "api" or not self.settings.key:
            messagebox.showwarning("模型未连接", "请先在“模型连接…”里选择 API 模式并保存密钥。", parent=self.win)
            return
        model = self.model.get().strip()
        if not model:
            messagebox.showwarning("缺少模型", "请填写模型 ID。", parent=self.win)
            return
        self.history.append({"role": "user", "content": text})
        self._append("user", f"你\n{text}\n\n")
        self.input.delete("1.0", "end")
        self.streaming = True
        self.stop_event.clear()
        self.reasoning_buf = ""
        self.content_buf = ""
        self.assistant_started = False
        self.send_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.status.configure(text="正在思考…")
        threading.Thread(target=self._worker, args=(model,), daemon=True).start()

    def _worker(self, model: str):
        try:
            evidence = ""
            if self.research.get():
                self.events.put(("status", "正在查项目源码…"))
                evidence = research_context(self.endpoint, self.token, self.history[-1]["content"])
            messages = [{"role": "system", "content": SYSTEM_PROMPT}]
            messages.extend(self._context_messages())
            if evidence:
                messages.append({"role": "system", "content": evidence})
            messages.append(self.history[-1])
            stream_chat(self.settings, model, messages, self.stop_event,
                        lambda chunk: self.events.put(("reasoning", chunk)),
                        lambda chunk: self.events.put(("content", chunk)),
                        lambda content, reasoning, stopped: self.events.put(
                            ("done", content, reasoning, stopped)),
                        lambda error: self.events.put(("error", error)))
        except Exception as error:  # noqa: BLE001
            self.events.put(("error", _friendly_error(error)))

    def _poll(self):
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "status":
                    self.status.configure(text=event[1])
                elif kind == "reasoning":
                    self._append_reasoning(event[1])
                    self.status.configure(text="思考中…")
                elif kind == "content":
                    self._append_content(event[1])
                    self.status.configure(text="正在回答…")
                elif kind == "done":
                    self._finish(*event[1:])
                elif kind == "error":
                    self._append("error", f"出错了：{event[1]}\n\n")
                    self.status.configure(text="请求未完成")
                    self._end_stream()
        except queue.Empty:
            pass
        if self.win.winfo_exists():
            self.win.after(60, self._poll)

    def _finish(self, content: str, reasoning: str, stopped: bool):
        if not content.strip():
            self._start_assistant()
            self._append("assistant", "（模型没有返回正文，请重试或换模型。）\n\n")
        else:
            self.chat.configure(state="normal")
            self.chat.insert("end", "\n", "assistant")
            self.chat.see("end")
            self.chat.configure(state="disabled")
        if reasoning and not self.reasoning_buf:
            self._append_reasoning(reasoning)
        self.history.append({"role": "assistant", "content": content})
        self.status.configure(text="已停止" if stopped else "完成")
        self._end_stream()
        self._save()

    def _end_stream(self):
        self.streaming = False
        self.send_button.configure(state="normal")
        self.stop_button.configure(state="disabled")

    def stop(self):
        if self.streaming:
            self.stop_event.set()
            self.status.configure(text="正在停止…")

    def new_chat(self):
        if self.streaming:
            self.stop()
        self._save()
        self.history.clear()
        self.session_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.chat.configure(state="normal")
        self.chat.delete("1.0", "end")
        self.chat.configure(state="disabled")
        self.reasoning.configure(state="normal")
        self.reasoning.delete("1.0", "end")
        self.reasoning.configure(state="disabled")
        self.assistant_started = False
        self.status.configure(text="新对话")

    def _context_messages(self):
        """保留最近连续对话，避免长会话把模型上下文撑爆；完整记录仍保存在本机会话文件。"""
        items, chars = [], 0
        for message in reversed(self.history[:-1]):
            size = len(str(message.get("content", "")))
            if items and (len(items) >= 40 or chars + size > 60000):
                break
            items.append(message)
            chars += size
        return list(reversed(items))

    def load_latest(self):
        """从本机会话文件恢复上一轮对话，作为跨重启的短期记忆。"""
        try:
            files = sorted((self.runtime / "chat").glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)
            if not files:
                self.status.configure(text="还没有可继续的会话")
                return
            data = json.loads(files[0].read_text(encoding="utf-8"))
            messages = [m for m in data.get("messages", [])
                        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content")]
        except (OSError, ValueError, TypeError):
            self.status.configure(text="会话记录读取失败")
            return
        if not messages:
            self.status.configure(text="上一次会话没有可用消息")
            return
        self.history = messages[-60:]
        self.chat.configure(state="normal")
        self.chat.delete("1.0", "end")
        self.chat.configure(state="disabled")
        self.assistant_started = False
        for message in self.history:
            role = message["role"]
            self._append("user" if role == "user" else "assistant",
                         f"你\n{message['content']}\n\n" if role == "user" else f"{message['content']}\n\n")
        self.session_id = files[0].stem
        if data.get("model"):
            self.model.set(data["model"])
        self.status.configure(text=f"已恢复 {len(self.history)} 条历史消息")

    def _save(self):
        if not self.history:
            return
        try:
            directory = self.runtime / "chat"
            directory.mkdir(parents=True, exist_ok=True)
            path = directory / f"{self.session_id}.json"
            path.write_text(json.dumps({
                "model": self.model.get().strip(),
                "updatedAt": datetime.now().isoformat(timespec="seconds"),
                "messages": self.history,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def close(self):
        self.stop()
        self._save()
        try:
            self.win.destroy()
        except tk.TclError:
            pass


def open_chat(parent: tk.Misc, runtime: Path, endpoint: str, token: str, on_settings=None) -> ChatPanel:
    return ChatPanel(parent, runtime, endpoint, token, on_settings)
