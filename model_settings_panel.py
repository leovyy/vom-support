"""模型连接表单。测试当前输入，保存后才供下一条玩家反馈使用。"""

from datetime import datetime
import tkinter as tk
from tkinter import ttk

from model_connection import ConnectionFailure, check_connection
from model_settings import ModelSettings, apply_settings, read_settings, runtime_path


MODES = {"内嵌 Agent · 模型 API": "api", "Codex 登录账号": "codex",
         "外部 Agent · MCP 回填": "mcp", "仅提示 · 人工处理": "none"}
MODE_TEXT = {"api": "使用服务商的 API 地址、模型和密钥。", "codex": "使用本机 Codex 已登录的 ChatGPT 账号。",
             "mcp": "由本机 Codex CLI 调用客服 MCP，把结果回填到草稿。", "none": "只接收提示，客服自行回复。"}
DEFAULT_CODEX = "跟随 Codex 默认模型"
STATUS_COLOR = {"muted": "#42564e", "working": "#3f5249", "success": "#17644b", "error": "#8b3f2e"}


def tooltip(control, text):
    timer = window = None

    def show():
        nonlocal timer, window
        timer = None
        window = tk.Toplevel(control)
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.geometry(f"+{control.winfo_rootx()}+{control.winfo_rooty() + control.winfo_height() + 5}")
        tk.Label(window, text=text, justify="left", wraplength=300, padx=9, pady=6,
                 bg="#233a32", fg="#f6f8f6").pack()

    def enter(_event):
        nonlocal timer
        if timer is None and window is None:
            timer = control.after(450, show)

    def clear(_event):
        nonlocal timer, window
        if timer is not None:
            control.after_cancel(timer)
            timer = None
        if window is not None:
            window.destroy()
            window = None

    control.bind("<Enter>", enter, add="+")
    for event in ("<Leave>", "<ButtonPress>", "<Destroy>"):
        control.bind(event, clear, add="+")


class ModelSettingsPanel:
    def __init__(self, dialog, body, pool, applied, verification, saved_status):
        self.dialog, self.pool, self.applied = dialog, pool, applied
        self.verification, self.saved_status = verification, saved_status
        self.working = False
        self.failed = None
        self.catalog_key = None
        self.catalog_models = ()
        try:
            self.saved = read_settings()
        except (OSError, ValueError, KeyError):
            self.saved = ModelSettings()
        initial = next((title for title, value in MODES.items() if value == self.saved.mode), next(iter(MODES)))
        self.mode = tk.StringVar(dialog, value=initial)
        self.url = tk.StringVar(dialog, value=self.saved.url)
        self.api_model = tk.StringVar(dialog, value=self.saved.model)
        self.codex_model = tk.StringVar(dialog, value=self.saved.codex_model or DEFAULT_CODEX)
        self.key = tk.StringVar(dialog, value=self.saved.key)

        ttk.Label(body, text="模型连接", font=("Microsoft YaHei UI", 11, "bold")).pack(anchor="w")
        self.status = ttk.Label(body, justify="left", wraplength=410, font=("Microsoft YaHei UI", 9, "bold"))
        self.status.pack(fill="x", anchor="w", pady=(4, 14))
        self.mode_control = ttk.Combobox(body, textvariable=self.mode, values=tuple(MODES), state="readonly", width=48)
        self.mode_control.pack(fill="x")
        self.detail = ttk.Label(body, wraplength=410, justify="left")
        self.detail.pack(fill="x", pady=(5, 8))
        self.fields = ttk.Frame(body)
        self.fields.pack(fill="x")
        self.api_fields = ttk.Frame(self.fields)
        presets = ttk.Frame(self.api_fields)
        presets.pack(fill="x", pady=(0, 4))
        ttk.Label(presets, text="常用服务").pack(side="left")
        ttk.Button(presets, text="豆包 · 火山方舟", command=self.use_ark).pack(side="left", padx=(8, 0))
        ttk.Button(presets, text="DeepSeek", command=self.use_deepseek).pack(side="left", padx=(6, 0))
        self.url_entry = self.entry(self.api_fields, "API 根地址", self.url)
        self.key_entry = self.entry(self.api_fields, "API 密钥", self.key, show="•")
        tooltip(self.url_entry, "填写服务商的 API 根地址。使用 OpenAI 兼容网关时保留要求的 /v1 路径。")
        tooltip(self.key_entry, "密钥由 Windows 本机加密保存。验证时仅发给填写的 API 服务。")
        ttk.Label(self.api_fields, wraplength=400, foreground="#42564e",
                  text="豆包：根地址 https://ark.cn-beijing.volces.com/api/v3，模型填推理接入点 ID（ep-...）或模型名。").pack(anchor="w", pady=(4, 0))

        self.model_fields = ttk.Frame(self.fields)
        ttk.Label(self.model_fields, text="模型").pack(anchor="w", pady=(6, 3))
        row = ttk.Frame(self.model_fields)
        row.pack(fill="x")
        self.model = ttk.Combobox(row, width=31)
        self.model.pack(side="left", fill="x", expand=True)
        self.read = ttk.Button(row, text="读取模型", command=lambda: self.start(True))
        self.read.pack(side="right", padx=(8, 0))
        tooltip(self.read, "从 API 服务或本机 Codex 读取候选模型。选择后点验证连接，确认该模型能回复。")

        self.feedback = ttk.Label(body, wraplength=410, justify="left")
        self.feedback.pack(fill="x", pady=(12, 10))
        actions = ttk.Frame(body)
        actions.pack(fill="x")
        self.verify = ttk.Button(actions, text="验证连接", command=lambda: self.start(False))
        self.verify.pack(side="left")
        self.save_button = ttk.Button(actions, text="保存设置", command=self.save)
        self.save_button.pack(side="right")
        tooltip(self.verify, "用当前输入发送一条测试请求。MCP 模式同时验证草稿回填。验证不会保存设置或向玩家发消息。")

        self.mode_control.bind("<<ComboboxSelected>>", self.switch_mode)
        for variable in (self.url, self.api_model, self.codex_model, self.key):
            variable.trace_add("write", self.edited)
        self.switch_mode()

    def use_ark(self):
        self.url.set("https://ark.cn-beijing.volces.com/api/v3")
        self.set_feedback("已填方舟根地址。模型填推理接入点 ID（ep-...）或 doubao 模型名，密钥填 ARK_API_KEY。")

    def use_deepseek(self):
        self.url.set("https://api.deepseek.com")
        self.set_feedback("已填 DeepSeek 根地址。工作对话建议 deepseek-v4-pro（会返回思考过程），追求速度用 deepseek-flash。")

    @staticmethod
    def entry(parent, title, variable, **options):
        ttk.Label(parent, text=title).pack(anchor="w", pady=(6, 3))
        entry = ttk.Entry(parent, textvariable=variable, **options)
        entry.pack(fill="x")
        return entry

    def current(self):
        codex = self.codex_model.get().strip()
        return ModelSettings(MODES[self.mode.get()], self.url.get().strip(), self.api_model.get().strip(),
                             self.key.get().strip(), "" if codex == DEFAULT_CODEX else codex)

    def catalog_identity(self, snapshot):
        return (snapshot.mode, snapshot.url, snapshot.key) if snapshot.mode == "api" else (snapshot.mode,)

    def switch_mode(self, _event=None):
        mode = self.current().mode
        for group in (self.api_fields, self.model_fields):
            group.pack_forget()
        if mode == "api":
            self.api_fields.pack(fill="x")
        if mode != "none":
            self.model.configure(textvariable=self.api_model if mode == "api" else self.codex_model)
            self.model_fields.pack(fill="x")
        self.detail.configure(text=MODE_TEXT[mode])
        self.edited()

    def set_feedback(self, message="", tone="muted"):
        self.feedback.configure(text=message, foreground=STATUS_COLOR[tone])

    def edited(self, *_args):
        if not self.working:
            self.set_feedback()
        self.refresh()

    def refresh(self):
        snapshot = self.current()
        none = snapshot.mode == "none"
        catalog = self.catalog_models if self.catalog_key == self.catalog_identity(snapshot) else ()
        options = catalog if snapshot.mode == "api" else (DEFAULT_CODEX, *catalog)
        self.model.configure(values=options)
        enabled = "disabled" if self.working or none else "normal"
        self.read.configure(state=enabled)
        self.verify.configure(state=enabled)
        self.save_button.configure(state="disabled" if self.working else "normal")
        verified = self.verification.get(snapshot.mode)
        active = self.saved.connection() == snapshot.connection()
        if none:
            status, tone = "人工处理 · 无需连接", "muted"
        elif self.working:
            status, tone = "正在检查连接…", "working"
        elif verified and verified[0] == snapshot.connection():
            status = f"已验证 · {verified[1]}" + ("" if active else " · 待保存")
            tone = "success"
        elif self.failed == snapshot.connection():
            status, tone = "连接未通过", "error"
        else:
            status, tone = ("尚未验证" if active else "有未保存的修改 · 待验证"), "muted"
        self.status.configure(text=status, foreground=STATUS_COLOR[tone])

    def start(self, list_models):
        snapshot = self.current()
        self.working = True
        self.set_feedback("正在读取模型列表…" if list_models else "正在等待测试回复…", "working")
        self.refresh()
        future = self.pool.submit(check_connection, snapshot, runtime_path(), list_models)

        def finish():
            if not future.done():
                self.dialog.after(100, finish)
                return
            self.working = False
            current = self.current()
            same = (self.catalog_identity(snapshot) == self.catalog_identity(current) if list_models else
                    snapshot.connection() == current.connection())
            if not same:
                self.set_feedback("连接设置已修改，请重新检查。")
            else:
                try:
                    result = future.result()
                except ConnectionFailure as error:
                    if not list_models:
                        self.verification.pop(snapshot.mode, None)
                        self.failed = snapshot.connection()
                    self.set_feedback(str(error), "error")
                except (OSError, ValueError, TypeError, KeyError):
                    if not list_models:
                        self.verification.pop(snapshot.mode, None)
                        self.failed = snapshot.connection()
                    self.set_feedback("连接设置或服务响应无法读取，请检查输入后重试。", "error")
                else:
                    if list_models:
                        self.catalog_key = self.catalog_identity(snapshot)
                        self.catalog_models = result.models
                        if snapshot.mode == "api" and not current.model and len(result.models) == 1:
                            self.api_model.set(result.models[0])
                    else:
                        # 验证状态绑定当时输入，避免保存或编辑后展示过期的绿灯。
                        self.verification[snapshot.mode] = (snapshot.connection(), datetime.now().strftime("%H:%M:%S"))
                        self.failed = None
                    self.set_feedback(result.message, "muted" if list_models else "success")
            self.refresh()

        self.dialog.after(100, finish)

    def save(self):
        current = self.current()
        try:
            apply_settings(current, persist=True)
        except (OSError, ValueError) as error:
            self.set_feedback(str(error), "error")
            return
        self.saved = current
        self.applied(self.saved_status)
        self.set_feedback(self.saved_status, "success")
        self.refresh()
