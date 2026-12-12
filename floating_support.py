"""Windows 群聊客服悬浮球。窗口绑定、截图轮询和草稿任务相互独立。"""

import argparse
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import sys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from uuid import uuid4

from PIL import Image, ImageTk

from floating_capture import MAIN_TITLES, Timeline, WindowProbe, title_key
from chat_panel import open_chat
from faq_cache import FAQCache, ObservedReplyCache
from desktop_activation import watch_activation
from desktop_alpha import FloatingAlpha
from floating_motion import animate, animations_enabled, ease_out, keyed_sprite
from agent_learning import record_turn, pending_path, record_reply_observation, record_unanswered
from agent_library import ensure as ensure_library, open_folder, review_tools, status as library_status
from model_settings import apply_settings, read_settings, runtime_path
from model_settings_panel import ModelSettingsPanel
from player_knowledge import PlayerKnowledge
from support_archive import AnswerRecord, BugRecord, SupportArchive
from support_panel import DraftPanel
from support_harness import post, run_harness
from support_dock import DragHalo
from support_visual import TINTS, ball_image
from tray_icon import TrayIcon


COLORS = {"paper": "#fbfaf5", "ink": "#172d27", "muted": "#3f5a51",
          "accent": "#175845", "ring": "#afe1bd", "off": "#34433d", "border": "#d4e2d6",
          "answer": "#edf4ed", "gold": "#b39668", "surface": "#f4f2e9"}
MASK = "#ff00ff"
VISUALS = Path(__file__).resolve().with_name("visuals")
MOTION = {"capture": 216, "release": 190, "popup": 183, "update": 230}

def request_draft(endpoint, token, name, update, previous="", knowledge=None, faq=None, observed=None):
    payload = {"group": name, "lines": update.lines, "agentResearch": True}
    first = update.root_index == len(update.lines) - 1
    text = update.case.original.text
    usable = first and not update.case.original.uncertain and not update.case.original.alternate
    if knowledge and usable and (hit := knowledge.hit(text)):
        return {**hit, "people": update.case.people(), "context": {"question": text, **hit}}
    if faq and usable and (hit := faq.hit(text)):
        return {**hit, "people": update.case.people(), "context": {"question": text, **hit}}
    # 同一问题至少两次出现且客服答复稳定时，才走“实际回复样本”的快速路径。
    if observed and usable and (hit := observed.hit(text)):
        return {**hit, "people": update.case.people(), "context": {"question": text, **hit}}
    if not first:
        payload.update(rootIndex=update.root_index, previousDraft=previous)
    question = post(endpoint, token, "/desktop/draft", payload)
    marker = knowledge.marker() if knowledge else ""
    if knowledge and usable:
        question["knowledgeLookupTerms"] = knowledge.hints(text)
    if observed and usable:
        # 单次观察只给风格参考，不直接当结论；仍交给模型按事实边界判断。
        question["replyStyleExamples"] = observed.examples(text)
    result = run_harness(question, endpoint, token, runtime_path())
    try:
        pending = record_turn(runtime_path(), str(question.get("question") or ""), result, question)
    except OSError:
        pending = 0
    if knowledge and usable:
        result["cacheValidatedScope"] = question.get("automaticCheck") == "PlayerBuffDuration" and bool(result.get("sources"))
        try:
            knowledge.observe(update.case.id, text, result, marker)
        except OSError:
            pass
    return {**result, "supplement": question.get("latestSupplement", ""),
            "context": question, "people": update.case.people(),
            "ocrAmbiguous": question.get("ocrAmbiguous", False),
            "ocrAlternate": question.get("ocrLatestAlternate") or question.get("ocrOriginalAlternate") or "",
            "pendingUpdates": pending}


def ask_draft(endpoint, token, context, history, question):
    prompt = {**context, "operatorQuestion": question, "operatorConversation": history[-5:], "automaticCheck": ""}
    return run_harness(prompt, endpoint, token, runtime_path())


def review_knowledge(endpoint, token, point):
    # 使用独立的查证任务，用户聊天、旧草稿和本次复核结果都不会写回群。
    payload = {"group": "客服知识复查", "lines": [{"text": point["question"], "sender": "knowledge-review"}],
               "agentResearch": True}
    question = post(endpoint, token, "/desktop/draft", payload)
    question["knowledgeReview"] = True
    result = run_harness(question, endpoint, token, runtime_path())
    try:
        record_turn(runtime_path(), str(question.get("question") or ""), result, question)
    except OSError:
        pass
    result["cacheValidatedScope"] = question.get("automaticCheck") == "PlayerBuffDuration" and bool(result.get("sources"))
    return result


@dataclass
class DraftCard:
    group_key: str
    name: str
    result: dict
    case: str = ""
    chat: list = field(default_factory=list)
    chat_busy: bool = False
    revision: int = 0
    project_generation: int = 0
    created_at: float = field(default_factory=time.monotonic)
    answered_at: float = 0.0
    reminded: bool = False


class FloatingBall:
    def __init__(self, root, probe, draft, receipt=None, ask=None, project=None, knowledge=None, audit=None, observed=None):
        self.root, self.probe, self.draft = root, probe, draft
        self.receipt = receipt
        self.ask = ask
        self.project = project
        self.knowledge, self.audit_knowledge = knowledge, audit
        self.observed = observed
        self.knowledge_notice = ""
        self.knowledge_unread = False
        self.knowledge_toast = None
        self.knowledge_busy = False
        self.review_busy = False
        self.knowledge_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="support-knowledge")
        self.review_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="knowledge-review")
        self.library_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="agent-library-review")
        self.library_review_version = ""
        self.project_changing = False
        self.project_generation = 0
        self.settings_dialog = None
        self.archive = SupportArchive(runtime_path() / "客服归档")
        try:
            ensure_library(runtime_path())
        except (OSError, IndexError):
            pass
        self.archive_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="support-archive")
        self.chat_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="support-chat")
        # 模型检查独立执行，不占用草稿、内部追问与截图线程。
        self.connection_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="model-connection")
        self.model_verification = {}
        self.archive_busy = False
        self.groups = {}
        self.binding_file = runtime_path() / "group-bindings.json"
        try:
            stored = json.loads(self.binding_file.read_text(encoding="utf8"))
            self.resume_groups = {title_key(name): name for name in stored if isinstance(name, str)}
        except (OSError, ValueError, TypeError):
            self.resume_groups = {}
        self.restore_at = 0.0
        self.capture_paused = set()
        self.checkpoints = deque(maxlen=60)
        self.record_checkpoints = os.environ.get("VOM_FLOAT_TRACE") == "1"
        self.events = Queue()
        self.alerts = deque(maxlen=30)
        self.security_alerts = deque(maxlen=50)
        self.security_toast = None
        self.timeout_toast = None
        self.cards = OrderedDict()
        self.unread_updates = OrderedDict()
        self.pending = OrderedDict()
        self.copied = deque(maxlen=40)
        self.capture_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="group-capture")
        self.reply_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="support-draft")
        self.panel = None
        self.chat_panel = None
        self.tray = None
        self.view = None
        self.displayed_card = None
        self.scanning = self.generating = self.binding = self.closed = False
        self.press = None
        self.dragged = False
        self.hover_target = None
        self.hover_epoch = 0
        self.hover_at = 0.0
        self.ball_paint = 0
        self.ball_mode = "idle"
        self.ball_diameter = 57
        self.presented_orb = None
        root.title("魔之谷客服悬浮球")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.wm_attributes("-transparentcolor", MASK)
        root.configure(bg=MASK)
        root.geometry(f"72x72+{max(0, root.winfo_screenwidth() - 123)}+160")
        self.halo = DragHalo(root)
        self.canvas = tk.Canvas(root, width=72, height=72, highlightthickness=0, bg=MASK,
                                takefocus=True)
        self.canvas.pack()
        self.orb = self.canvas.create_image(36, 36)
        self.ball_alpha = FloatingAlpha(root, MASK)
        self.orb_sources = {}
        self.orb_cache = OrderedDict()
        self.fallback_orb = None
        for name in ("jade", "amber"):
            path = VISUALS / f"orb-{name}.png"
            if path.is_file():
                with Image.open(path) as image:
                    self.orb_sources[name] = image.convert("RGBA")
        self.base_ball()
        self.canvas.bind("<ButtonPress-1>", self.down)
        self.canvas.bind("<B1-Motion>", self.move)
        self.canvas.bind("<ButtonRelease-1>", self.drop)
        self.canvas.bind("<Return>", lambda event: self.show_panel())
        self.canvas.bind("<Button-3>", self.menu)
        self.status = "拖到微信群开始读取，再拖到同一群停止。"
        root.after(150, self.drain)
        root.after(500, self.ensure_ball)
        root.after(850, self.poll)
        root.after(500, self.flush_archive)
        root.after(30000, self.check_unanswered)
        self.library_review_notified = False
        root.after(600000, self.check_library)
        if knowledge and project:
            root.after(3500, self.poll_knowledge)
        self.record("ready", mode=os.environ.get("VOM_SUPPORT_HARNESS", "api"))

    def record(self, event, **counts):
        if not self.record_checkpoints:
            return
        # 验收只保留状态、计数和时间。玩家消息、身份和草稿正文均不写入日志。
        self.checkpoints.append(dict(event=event, at=int(time.time()), active=len(self.groups), **counts))
        path = runtime_path() / "acceptance.json"
        fresh = path.with_suffix(".tmp")
        try:
            fresh.write_text(json.dumps(list(self.checkpoints)), encoding="utf-8")
            fresh.replace(path)
        except OSError:
            pass

    def set_status(self, message):
        self.status = message
        if self.panel and self.panel.winfo_exists() and self.status_text is not None:
            self.status_text.configure(text=self.status_line())
        if not self.press:
            self.base_ball()

    def status_line(self):
        return "\n".join(part for part in (self.status, self.knowledge_notice) if part)

    def check_library(self):
        """线上包版本变化时提示复核工具库和知识库，不自动提交任何内容。"""
        try:
            state = library_status(runtime_path())
        except (OSError, ValueError, TypeError):
            state = {}
        if state.get("reviewRequired") and not self.library_review_notified:
            self.library_review_notified = True
            reason = state.get("reviewReason") or "线上包版本变化，资料库需要复核。"
            self.set_status("线上包版本变化 · 工具库/知识库待复核")
            if self.tray:
                self.tray.notify("Agent 资料库需要复核", reason + "\n右键悬浮球 → 打开工具库/知识库。")
        version = str(state.get("onlineVersion") or "")
        if (state.get("reviewRequired") and version and version != self.library_review_version
                and getattr(self, "endpoint", "")):
            self.library_review_version = version

            def work():
                try:
                    report = review_tools(self.endpoint, self.token, runtime_path())
                    self.events.put(("library-review", report))
                except (OSError, ValueError, TypeError):
                    pass

            self.library_pool.submit(work)
        if not self.closed:
            self.root.after(600000, self.check_library)

    def poll_knowledge(self):
        if self.closed:
            return
        if not self.knowledge_busy and not self.project_changing:
            self.knowledge_busy = True
            allow_review = not self.review_busy and os.environ.get("VOM_SUPPORT_HARNESS", "api") != "none"

            def work():
                try:
                    settings = self.project(None)
                    status = self.knowledge.refresh(settings.get("root") if settings.get("ready") else None, allow_review)
                    self.events.put(("knowledge-status", status))
                except (OSError, ValueError, TypeError, KeyError):
                    self.knowledge.invalidate()
                finally:
                    self.events.put(("knowledge-done", None))

            self.knowledge_pool.submit(work)
        self.root.after(30000, self.poll_knowledge)

    def start_knowledge_review(self, point):
        if self.review_busy or self.closed or not self.audit_knowledge:
            return
        self.review_busy = True
        marker = self.knowledge.marker()

        def work():
            try:
                answer = self.audit_knowledge(point)
                self.knowledge.finish_review(point, answer, marker)
            except (OSError, ValueError, TypeError, KeyError):
                pass
            finally:
                self.events.put(("knowledge-review-done", None))

        self.review_pool.submit(work)

    def announce_knowledge(self):
        # 版本提示与草稿窗口分离，保持当前聊天焦点和正在查看的草稿。
        if self.knowledge_toast and self.knowledge_toast.winfo_exists():
            self.knowledge_toast.destroy()
        toast = tk.Toplevel(self.root)
        self.knowledge_toast = toast
        toast.withdraw()
        toast.overrideredirect(True)
        toast.attributes("-topmost", True)
        tk.Label(toast, text="玩家包已变更，正在复查知识库", bg=COLORS["accent"], fg=COLORS["paper"],
                 font=("Microsoft YaHei UI", 10), padx=14, pady=9).pack()
        toast.update_idletasks()
        from desktop_alpha import _ancestor, _get_style, _set_style
        hwnd = _ancestor(toast.winfo_id(), 2)
        _set_style(hwnd, -20, _get_style(hwnd, -20) | 0x08000000)
        x = max(4, self.root.winfo_x() - toast.winfo_reqwidth() - 12)
        toast.geometry(f"+{x}+{max(4, self.root.winfo_y())}")
        toast.deiconify()
        toast.after(4200, toast.destroy)

    def base_ball(self):
        self.paint_orb(self.ball_mode, self.ball_diameter)

    def ensure_ball(self):
        # Tk 首次映射、DPI 变化或 DWM 重排后，分层窗口可能被清空成透明。
        # 定期重提交当前帧，保证悬浮球不会只剩一个能点却看不见的窗口。
        if self.closed:
            return
        if self.root.winfo_ismapped() and self.ball_alpha.working:
            self.presented_orb = None
            self.base_ball()
        self.root.after(1500, self.ensure_ball)

    def paint_orb(self, state, size):
        dot = TINTS[state][0] if state in TINTS else (
            "#efba7e" if self.unread_updates or self.capture_paused or self.knowledge_unread else "#a9d8b9" if self.groups else None)
        key = state, size, dot
        if key == self.presented_orb:
            return
        if key not in self.orb_cache:
            asset = self.orb_sources.get("amber" if state == "stop" else "jade")
            self.orb_cache[key] = ball_image(asset, size, state, dot)
            if len(self.orb_cache) > 48:
                self.orb_cache.popitem(last=False)
        self.orb_cache.move_to_end(key)
        frame = self.orb_cache[key]
        if not self.ball_alpha.show(frame):
            self.fallback_orb = ImageTk.PhotoImage(keyed_sprite(frame, frame.size), master=self.canvas)
            self.canvas.itemconfigure(self.orb, image=self.fallback_orb)
        self.presented_orb = key

    def animate_ball(self, mode="idle", confirmed=False):
        self.ball_paint += 1
        paint = self.ball_paint
        self.ball_mode = mode
        origin = self.ball_diameter
        target = 57 if mode == "idle" else 61 if confirmed else 60

        def draw(progress):
            self.ball_diameter = round(origin + (target - origin) * ease_out(progress))
            self.base_ball()

        duration = MOTION["release" if mode == "stop" else "capture"] if confirmed else 125
        animate(self.root, duration if animations_enabled() else 0, draw,
                lambda: paint == self.ball_paint and not self.closed)
        if confirmed:
            self.root.after(260, lambda: self.animate_ball() if paint == self.ball_paint and not self.closed else None)

    def down(self, event):
        self.press = (event.x_root, event.y_root, event.x, event.y)
        self.dragged = False
        self.hover_at = 0.0
        self.halo.clear()

    def move(self, event):
        if not self.press:
            return
        x0, y0, dx, dy = self.press
        if abs(event.x_root - x0) + abs(event.y_root - y0) >= 8:
            if not self.dragged:
                self.animate_ball("check")
            self.dragged = True
        if self.dragged:
            self.place(self.root, event.x_root - dx, event.y_root - dy)
            self.preview_near(event.x_root, event.y_root)

    def preview_near(self, x, y):
        _, _, dx, dy = self.press
        point = x - dx + 36, y - dy + 36
        now = time.monotonic()
        if now - self.hover_at < .075:
            if self.hover_target:
                self.halo.follow(point)
            return
        self.hover_at = now
        candidate = self.probe.near_window(x, y)
        if candidate == self.hover_target:
            self.halo.follow(point)
            return
        self.hover_target = candidate
        self.hover_epoch += 1
        serial = self.hover_epoch
        if candidate is None:
            self.halo.clear()
            self.animate_ball("check")
            return
        hwnd, rect = candidate
        bound = next((group for group, _ in self.groups.values()
                      if group.hwnd == hwnd and group.caption not in MAIN_TITLES), None)
        known_title = os.environ.get("Support__Desktop__HistoryTitle", "")
        known = bool(known_title) and title_key(self.probe.caption(hwnd)) == title_key(known_title)
        mode = "stop" if bound else "start" if known else "check"
        self.halo.draw(rect, mode, point=point)
        self.animate_ball(mode)
        if bound or known:
            return

        def recognize():
            try:
                group = self.probe.inspect_window(hwnd)
            except (RuntimeError, OSError, ValueError):
                group = None
            self.events.put(("hover", (serial, group)))

        # 悬停的 OCR 在采集线程排队；移出窗口后丢弃过时结果。
        self.capture_pool.submit(recognize)

    @staticmethod
    def place(window, x, y):
        # 使用屏幕坐标，让第二块屏幕位于主屏左侧时也能拖动。
        user = ctypes.windll.user32
        user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user.GetAncestor.restype = wintypes.HWND
        user.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, wintypes.UINT]
        # 至少留 24 像素在虚拟屏幕内，避免拖到边缘后完全看不见。
        left, top = user.GetSystemMetrics(76), user.GetSystemMetrics(77)
        right, bottom = left + user.GetSystemMetrics(78), top + user.GetSystemMetrics(79)
        width = window.winfo_width() if window.winfo_width() > 1 else 72
        height = window.winfo_height() if window.winfo_height() > 1 else 72
        x = max(left - width + 24, min(int(x), right - 24))
        y = max(top - height + 24, min(int(y), bottom - 24))
        handle = user.GetAncestor(window.winfo_id(), 2)
        user.SetWindowPos(handle, None, int(x), int(y), 0, 0, 0x0015)

    def drop(self, event):
        self.press = None
        # 松手立即退出拖动状态，正常恢复等待中的群绑定和后台轮询。
        was_dragged, self.dragged = self.dragged, False
        if not was_dragged:
            self.show_panel()
            return
        if self.binding:
            return
        self.binding = True
        self.hover_epoch += 1
        self.hover_target = None
        # 直接在窗口层级中跳过助手的窗口，球、光幕和原卡留在原位等回执。
        self.resolve_drop((event.x_root, event.y_root))

    def resolve_drop(self, pos):
        nearby = self.probe.near_window(*pos)
        if not nearby:
            self.bind_group(None)
            return
        target, rect = nearby

        def work():
            # 落点已锁定，OCR 在只读线程执行，拖动不受识别耗时影响。
            try:
                group = self.probe.inspect_window(target)
                self.events.put(("binding-result", (group, rect)))
            except (RuntimeError, OSError, ValueError) as error:
                self.events.put(("binding-error", str(error)))

        self.capture_pool.submit(work)

    def bind_group(self, group, rect=None):
        self.binding = False
        if group is None:
            # 移动到非微信区域只改变球的位置，原来绑定的群继续读取。
            self.halo.clear()
            self.animate_ball()
            return
        key = title_key(group.name)
        if key in self.groups or key in self.resume_groups:
            removed = self.groups.pop(key, None)
            if removed:
                self.capture_pool.submit(self.probe.screen.drop_capture, removed[0].hwnd)
            self.resume_groups.pop(key, None)
            self.capture_paused.discard(key)
            self.alerts = deque((item for item in self.alerts if item.group_key != key), maxlen=30)
            self.cards = OrderedDict((item, card) for item, card in self.cards.items() if card.group_key != key)
            self.unread_updates = OrderedDict((item, card) for item, card in self.unread_updates.items() if card.group_key != key)
            self.pending = OrderedDict((item, job) for item, job in self.pending.items() if item[0] != key)
            if self.displayed_card and self.displayed_card.group_key == key:
                self.displayed_card = None
                if self.panel and self.panel.winfo_exists():
                    self.panel.withdraw()
            self.set_status(f"已停止读取 {group.name}。")
            self.record("unbound")
            pulse = "stop"
        else:
            self.groups[key] = (group, Timeline())
            self.set_status(f"正在建立历史基线 · {len(self.groups)} 个群")
            self.record("bound")
            pulse = "start"
        self.save_bindings()
        if rect:
            self.halo.flash(rect, pulse)
        self.animate_ball(pulse, confirmed=True)

    def resume_bound_group(self, name):
        # 只在已授权的同一群恢复测试进程时复位绑定，不切微信会话或模拟输入。
        confirmed = os.environ.get("Support__Desktop__HistoryTitle", "")
        if confirmed and title_key(confirmed) == title_key(name):
            self.resume_groups[title_key(name)] = name
            self.save_bindings()

    def save_bindings(self):
        # 更新只替换程序；已绑定和暂未打开的目标群保留在独立的数据目录。
        names = [*self.resume_groups.values(), *(group.name for group, _ in self.groups.values())]
        temporary = self.binding_file.with_suffix(".tmp")
        try:
            temporary.write_text(json.dumps(names, ensure_ascii=False), encoding="utf8")
            temporary.replace(self.binding_file)
        except OSError:
            self.set_status("暂时无法保存群绑定。")

    def restore_bindings(self):
        self.restore_at = time.monotonic() + 8
        self.binding = True
        names = tuple(self.resume_groups.values())

        def work():
            restored = []
            for name in names:
                try:
                    group = self.probe.find_group(name)
                    if group and title_key(group.name) == title_key(name):
                        restored.append(group)
                except (RuntimeError, OSError, ValueError):
                    continue
            self.events.put(("restored-bindings", restored))

        self.capture_pool.submit(work)

    def poll(self):
        if self.resume_groups and not (self.scanning or self.binding or self.dragged) and time.monotonic() >= self.restore_at:
            self.restore_bindings()
        if not self.scanning and not self.binding and self.groups:
            self.scanning = True
            bindings = tuple(self.groups.items())

            def work():
                rows = []
                self.probe.screen.keep_captures({group.hwnd for _, (group, _) in bindings})
                for key, (group, timeline) in bindings:
                    try:
                        current, messages, latest, source = self.probe.read_bound(group)
                        rows.append((key, timeline, current, messages, latest, source, ""))
                    except (RuntimeError, OSError, ValueError) as error:
                        rows.append((key, timeline, group, [], False, "", str(error)))
                self.events.put(("capture", rows))

            self.capture_pool.submit(work)
        self.root.after(1600, self.poll)

    def add_jobs(self, results):
        self.scanning = False
        waiting = None
        read = 0
        browsing = 0
        minimized = 0
        for key, timeline, group, messages, latest, source, error in results:
            current = self.groups.get(key)
            if not current or current[1] is not timeline:
                continue
            if group != current[0]:
                # 确认同群换了句柄时保留时间线、已见消息与同一玩家的续答状态。
                self.groups[key] = (group, timeline)
                self.record("capture_rebound")
            if error:
                waiting = error
                if key not in self.capture_paused:
                    # 验收区分等待窗口和群里安静，只记状态变化，不记录群名或聊天内容。
                    self.capture_paused.add(key)
                    self.record("capture_paused")
                continue
            if key in self.capture_paused:
                self.capture_paused.discard(key)
                self.record("capture_resumed", latest=latest)
            # 窗口如果从历史页最小化，等待用户回到最新页再恢复实时提示。
            if source == "ocr":
                timeline.last_visible_latest = latest
            else:
                latest &= timeline.last_visible_latest
            read += 1
            browsing += int(not latest)
            minimized += int(source == "uia")
            was_ready = timeline.previous is not None and timeline.source == source
            jobs = timeline.ingest(messages, latest, source)
            for sent in timeline.posted:
                self.observe_reply(key, sent, timeline)
            for alert in timeline.security_alerts:
                self.raise_security_alert(key, group.name, alert)
            if not was_ready and timeline.previous is not None:
                self.record("live_ready", visible=len(messages), source=source)
            if timeline.new_text_count:
                self.record("new_text", count=timeline.new_text_count, candidates=len(jobs), source=source)
            if timeline.unverified_followups:
                self.record("followup_held", count=timeline.unverified_followups, source=source)
            for job in jobs:
                self.record("captured_feedback", case=job.case.id, revision=job.revision,
                            same_sender=job.followup, source=source, ocr_review=bool(job.lines[-1].get("ocrUncertain")))
                # 同一草稿有多条待处理补充时只送最新版本，排队位置保持不变。
                self.pending[key, job.case.id] = (timeline, group.name, job)
                if len(self.pending) > 50:
                    self.pending.popitem(last=False)
        if browsing and browsing == read and not waiting:
            self.set_status("正在读历史页 · 回到群聊最新消息后开始实时提示")
        elif read:
            status = f"{read} 个群读取中"
            if minimized:
                status += f" · {minimized} 个群最小化，读取文字"
            if waiting:
                status += f" · {len(self.groups) - read} 个等待窗口"
            self.set_status(status)
        elif waiting:
            self.set_status(waiting)
        self.next_reply()

    def next_reply(self):
        if self.generating or self.project_changing or not self.pending:
            return
        self.generating = True
        card_key, (timeline, name, update) = self.pending.popitem(last=False)
        card = self.cards.get(card_key)
        if update.joined and card is not None and card.revision == update.revision - 1:
            self.generating = False
            result = {**card.result, "people": update.case.people()}
            self.finish_draft(card_key, timeline, name, update, result)
            self.root.after(0, self.next_reply)
            return
        previous = card.result.get("reply", "") if card and card.result.get("modelCompleted") else ""

        def work():
            try:
                result = self.draft(name, update, previous)
            except (OSError, ValueError):
                result = dict(kind="error", question="", reply="草稿暂未生成，可以先回原群核对。",
                              note="本机客服服务或模型 API 暂不可用。")
            self.events.put(("draft", (card_key, timeline, name, update, result)))

        self.reply_pool.submit(work)

    def finish_draft(self, card_key, timeline, name, update, result):
        current = self.groups.get(card_key[0])
        if not current or current[1] is not timeline or update.revision != update.case.revision:
            return
        if result.get("kind") == "ignore":
            return
        card = self.cards.get(card_key)
        # 新增同问玩家只补名字，沿用原有答复步骤；真正的续答使用自己的消息修订号。
        step_revision = card.result.get("archiveRevision", card.revision) if update.joined and card else update.revision
        result = {**result, "people": update.case.people(), "archiveRevision": step_revision}
        archive = getattr(self, "archive", None)
        if archive:
            shots = [update.case.original.evidence, *(part.evidence for part in update.case.supplements)]
            self.archive_answer(update.case.id, update.revision, name, result, shots)
        pending = int(result.get("pendingUpdates") or 0)
        if pending and self.tray:
            self.tray.notify("Agent 有新的更新候选",
                             f"已记录 {pending} 条判断或待升级工具。右键托盘 → Agent 更新候选 查看。")
        try:
            ensure_library(runtime_path())
        except (OSError, IndexError):
            pass
        if result.get("modelCompleted"):
            update.case.expect_detail(result.get("reply", ""))
        fields = dict(case=update.case.id, revision=update.revision, model=bool(result.get("modelCompleted")),
                      researched=bool(result.get("researchPerformed")), history=result.get("historyMatches", 0),
                      sources=len(result.get("sources", [])), mode=result.get("modelMode", os.environ.get("VOM_SUPPORT_HARNESS", "api")),
                      reproduction=(result.get("reproduction") or {}).get("state", ""))
        if card:
            if card.result.get("modelCompleted") and not result.get("modelCompleted"):
                # 更新失败时保留上一版有效草稿，便于客服继续核对。
                self.record("draft_update_failed", popup=False, **fields)
                return
            card.result = result
            card.revision = update.revision
            self.cards.move_to_end(card_key)
            if self.displayed_card is card and self.panel and self.panel.winfo_viewable():
                self.refresh_card(card)
            else:
                self.unread_updates[card_key] = card
                self.base_ball()
            self.record("draft_updated", popup=False, **fields)
            self.track_reproduction(card_key, card)
            return
        card = DraftCard(card_key[0], name, result, update.case.id, revision=update.revision,
                         project_generation=self.project_generation)
        self.cards[card_key] = card
        if len(self.cards) > 120:
            expired, _ = self.cards.popitem(last=False)
            self.unread_updates.pop(expired, None)
        if update.case.draft_recorded:
            self.unread_updates[card_key] = card
            self.base_ball()
            self.record("draft_updated", popup=False, **fields)
            self.track_reproduction(card_key, card)
            return
        update.case.draft_recorded = True
        occupied = bool(self.alerts) and self.panel and self.panel.winfo_viewable()
        self.alerts.append(card)
        if occupied and self.read_button and self.read_button.winfo_exists():
            self.read_button.configure(text=f"已阅 ({len(self.alerts)})")
            self.record("draft_queued", popup=False, **fields)
        else:
            self.show_panel(entrance=True)
            self.record("draft_shown", popup=True, **fields)
        self.track_reproduction(card_key, card)

    def track_reproduction(self, key, card):
        reproduction = card.result.get("reproduction") or {}
        job_id = reproduction.get("jobId")
        if reproduction.get("state") != "pending" or not job_id or not self.receipt:
            return

        def poll():
            if self.closed or self.cards.get(key) is not card or card.result.get("reproduction") is not reproduction:
                return

            def work():
                try:
                    receipt = self.receipt(job_id)
                except (OSError, ValueError):
                    receipt = None
                self.events.put(("receipt", (key, card, reproduction, receipt, poll)))

            self.capture_pool.submit(work)

        self.root.after(6000, poll)

    def apply_receipt(self, key, card, previous, receipt, poll):
        if self.cards.get(key) is not card or card.result.get("reproduction") is not previous:
            return
        if not receipt or receipt.get("state") == "pending":
            self.root.after(6000, poll)
            return
        # 长测试补写同一张卡片的客观回执，已关闭的卡片用角标提示，无需重新调用模型或弹窗。
        card.result["reproduction"] = receipt
        if self.displayed_card is card and self.panel and self.panel.winfo_viewable():
            self.refresh_card(card)
        else:
            self.unread_updates[key] = card
            self.base_ball()
        self.record("reproduction_completed", case=key[1], reproduction=receipt.get("state"), popup=False)

    def drain(self):
        try:
            while True:
                kind, content = self.events.get_nowait()
                if kind == "binding-result":
                    self.bind_group(*content)
                elif kind == "hover":
                    serial, group = content
                    if serial == self.hover_epoch and self.hover_target and self.press:
                        if group:
                            key = title_key(group.name)
                            mode = "stop" if key in self.groups or key in self.resume_groups else "start"
                            self.halo.draw(self.hover_target[1], mode)
                            self.animate_ball(mode)
                        else:
                            self.halo.clear()
                            self.animate_ball("check")
                elif kind == "restored-bindings":
                    self.binding = False
                    for group in content:
                        key = title_key(group.name)
                        if key in self.resume_groups:
                            self.resume_groups.pop(key)
                            self.bind_group(group)
                elif kind == "binding-error":
                    self.binding = False
                    self.halo.clear()
                    self.animate_ball()
                    self.set_status(content)
                    self.show_panel()
                elif kind == "capture":
                    self.add_jobs(content)
                elif kind == "receipt":
                    self.apply_receipt(*content)
                elif kind == "chat":
                    self.finish_chat(*content)
                elif kind == "archive-flush":
                    self.archive_busy = False
                elif kind == "library-review":
                    tools = content.get("tools", {}) if isinstance(content, dict) else {}
                    ok = sum(1 for item in tools.values() if item.get("ok"))
                    if self.tray:
                        self.tray.notify("Agent 工具库复核完成",
                                         f"{content.get('version', '当前版本')}：{ok}/{len(tools)} 个工具重跑成功。\n右键 → 打开工具库查看。")
                elif kind == "knowledge-status":
                    self.knowledge_notice = content.headline
                    self.knowledge_unread |= content.changed
                    self.set_status(self.status)
                    self.record("knowledge_release_changed" if content.changed else "knowledge_checked")
                    if content.changed:
                        self.announce_knowledge()
                    if content.pending:
                        self.start_knowledge_review(content.pending)
                elif kind == "knowledge-done":
                    self.knowledge_busy = False
                elif kind == "knowledge-review-done":
                    self.review_busy = False
                else:
                    self.generating = False
                    self.finish_draft(*content)
                    self.next_reply()
        except Empty:
            pass
        if not self.closed:
            self.root.after(125, self.drain)

    def show_panel(self, entrance=False, recent=False):
        if not entrance and self.knowledge_unread:
            self.knowledge_unread = False
            self.base_ball()
        if self.panel:
            self.panel.destroy()
        panel = self.panel = tk.Toplevel(self.root)
        panel.withdraw()
        if entrance:
            panel.overrideredirect(True)
        self.read_button = None
        self.view = self.status_text = None
        updated = not entrance and bool(self.unread_updates)
        if updated:
            _, self.displayed_card = self.unread_updates.popitem(last=True)
            self.base_ball()
        else:
            self.displayed_card = (next(reversed(self.cards.values())) if recent and self.cards else
                                   self.alerts[0] if self.alerts else None)
        panel.title("魔之谷客服提示")
        panel.attributes("-topmost", True)
        panel.resizable(False, False)
        panel.configure(bg=COLORS["paper"])
        area = tk.Frame(panel, bg=COLORS["paper"], padx=17, pady=15, highlightthickness=1,
                        highlightbackground=COLORS["gold"])
        area.pack(fill="both", expand=True)

        def label(value, color="ink", size=10, bold=False):
            item = tk.Label(area, text=value, anchor="w", justify="left", wraplength=340,
                            bg=COLORS["paper"], fg=COLORS[color],
                            font=("Microsoft YaHei UI", size, "bold" if bold else "normal"))
            item.pack(fill="x", pady=(0, 6))
            return item

        if self.displayed_card:
            card = self.displayed_card
            compact = recent or updated
            self.view = DraftPanel(area, COLORS, card, self.copy, panel.withdraw if compact else self.dismiss,
                                   self.start_chat, self.activate_drawer, compact=compact)
            if not compact:
                self.read_button = self.view.read_button
                self.read_button.configure(text=f"已阅 ({len(self.alerts)})")
            self.view.render()
        elif self.groups:
            label("客服提示", "accent", 13, True)
            self.status_text = label(self.status_line(), "muted", 9)
            for group, _ in list(self.groups.values())[:6]:
                label(group.name[:90], "muted")
        else:
            label("客服提示", "accent", 13, True)
            self.status_text = label(self.status_line(), "muted", 9)
        panel.update_idletasks()
        x = self.root.winfo_x() - panel.winfo_reqwidth() - 9
        if x < 0:
            x = self.root.winfo_x() + 70
        y = max(0, min(self.root.winfo_y(), panel.winfo_screenheight() - panel.winfo_reqheight() - 70))
        if entrance:
            # 自动提示不激活窗口，沿球的方向平移少量像素并淡入。
            user = self.halo.user
            handle = user.GetAncestor(panel.winfo_id(), 2)
            flags = user.GetWindowLongW(handle, -20)
            user.SetWindowLongW(handle, -20, flags | 0x08000000)
            duration = MOTION["popup"] if animations_enabled() else 0
            toward_ball = 1 if x < self.root.winfo_x() else -1
            if duration:
                panel.attributes("-alpha", .34)
            panel.deiconify()
            panel.update_idletasks()
            # Tk 取消隐藏时可能重建系统窗口，按实际显示的句柄补齐非激活样式。
            actual = user.GetAncestor(panel.winfo_id(), 2)
            flags = user.GetWindowLongW(actual, -20)
            user.SetWindowLongW(actual, -20, flags | 0x08000000)

            def draw(progress):
                eased = ease_out(progress)
                panel.attributes("-alpha", .34 + .66 * eased)
                self.place(panel, x + toward_ball * round(15 * (1 - eased)), y)

            animate(panel, duration, draw, lambda: self.panel is panel and panel.winfo_exists())
        else:
            panel.deiconify()
            self.place(panel, x, y)

    def refresh_card(self, card):
        # 在原窗口更新现有控件和复制目标，不重建窗口或重播入场动效。
        if self.view and self.displayed_card is card:
            self.view.render()
            self.view.people.configure(fg=COLORS["gold"])
            current = self.view
            self.root.after(MOTION["update"], lambda: current.people.configure(fg=COLORS["accent"])
                            if self.view is current and current.people.winfo_exists() else None)

    def activate_drawer(self):
        # 用户主动展开后可输入，自动弹卡仍保持不抢焦点。
        self.panel.update_idletasks()
        user = self.halo.user
        hwnd = user.GetAncestor(self.panel.winfo_id(), 2)
        user.SetWindowLongW(hwnd, -20, user.GetWindowLongW(hwnd, -20) & ~0x08000000)
        y = min(self.panel.winfo_y(), self.panel.winfo_screenheight() - self.panel.winfo_reqheight() - 46)
        self.place(self.panel, self.panel.winfo_x(), max(0, y))

    def start_chat(self, card, question):
        context = card.result.get("context")
        if not self.ask or not context or self.project_changing:
            return False
        if card.project_generation != self.project_generation:
            self.set_status("这条草稿关联修改前的项目目录，请在新问题中核对当前源码。")
            return False
        history = [dict(item) for item in card.chat if item.get("answer")]
        turn = {"question": question}
        card.chat.append(turn)
        card.chat_busy = True

        def work():
            try:
                result = self.ask(context, history, question)
            except (OSError, ValueError):
                result = {}
            self.events.put(("chat", (card, turn, result)))

        self.chat_pool.submit(work)
        return True

    def finish_chat(self, card, turn, result):
        card.chat_busy = False
        turn["answer"] = result.get("reply") if result.get("modelCompleted") else "此次未收到模型答复，可以重新提问。"
        if result.get("modelCompleted"):
            self.archive_answer(card.case + "-desk-" + uuid4().hex[:8], 1, card.name,
                                {**result, "people": ["客服"], "question": turn["question"], "context": card.result.get("context")},
                                (), "内部追问")
        if self.view and self.displayed_card is card and self.panel and self.panel.winfo_exists():
            self.view.render_chat()

    def archive_answer(self, case, revision, group, result, captures, kind="草稿"):
        mode = result.get("modelMode") or os.environ.get("VOM_SUPPORT_HARNESS", "api")
        writer = {"codex": "Codex（登录）", "api": "API Agent", "mcp": "MCP Agent", "knowledge": "知识库"}.get(mode, "客服助手")
        release = (result.get("reproduction") or {}).get("playerRelease") or (result.get("version", "") if result.get("knowledgeHit") else "")
        context = result.get("context") or {}
        # 没有可装载玩家包时仍记录本机线上包版本，避免台账只写“玩家版本待核”。
        online = re.search(r"本机 Online/Server 包为 ([^，]+)", context.get("version", ""))
        version = release or (f"本机 {online.group(1)} · 线上待核" if online else
                              ("玩家版本待核 · 本机 " + context["playerRelease"] if context.get("playerRelease") else "玩家版本待核"))
        question = result.get("question", "")
        if result.get("supplement"):
            question += "\n补充  " + result["supplement"]
        if kind == "已观察群回复":
            writer = "本机微信账号"
        elif not result.get("modelCompleted"):
            writer = "待人工核对"
        # 模型未完成时不把兜底提示写进“客服答复”，避免台账里出现看似可发送的假答复。
        answer = result.get("reply", "") if (result.get("modelCompleted") or kind == "已观察群回复") else ""
        entry = AnswerRecord(case, revision, group, "、".join(result.get("people") or ["昵称待核对"]),
                             question, answer, writer, version, kind, time.time(),
                             step_revision=result.get("archiveRevision", 0))
        self.archive_pool.submit(self.archive.write, entry, tuple(captures))
        # 模型判定为疑似源码缺陷时单独进“待修复”表，不复用问答表，避免客服答复和历史混在一起。
        if kind == "草稿" and result.get("kind") == "investigate":
            text = question + "\n" + str(result.get("note", ""))
            priority = "高" if re.search(r"闪退|掉线|无法登录|进不去|充值|回档|丢失|复制|刷|封号", text) else "中"
            bug = BugRecord(
                case=case, group=group, people="、".join(result.get("people") or ["昵称待核对"]),
                question=question, cause=str(result.get("note", "")),
                sources="、".join(str(item) for item in result.get("sources", [])),
                version=version, reproduction=str((result.get("reproduction") or {}).get("state", "未运行")),
                status="待确认", priority=priority, writer=writer, timestamp=time.time(), reply=answer)
            self.archive_pool.submit(self.archive.write_bug, bug)
        self.flush_archive(schedule=False)

    def flush_archive(self, schedule=True):
        if not self.closed and not self.archive_busy:
            self.archive_busy = True

            def work():
                try:
                    self.archive.flush()
                    self.archive.flush_bugs()
                finally:
                    self.events.put(("archive-flush", None))

            self.archive_pool.submit(work)
        if schedule and not self.closed:
            self.root.after(20000, self.flush_archive)

    def copy(self, text):
        if text:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            if self.displayed_card:
                self.copied.append((time.monotonic(), self.displayed_card, dict(self.displayed_card.result)))

    def group_rect(self, group_key):
        current = self.groups.get(group_key)
        if not current or not getattr(current[0], "hwnd", 0):
            return None
        rect = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(current[0].hwnd, ctypes.byref(rect)):
            return None
        if rect.right - rect.left < 200 or rect.bottom - rect.top < 160:
            return None
        return rect.left, rect.top, rect.right, rect.bottom

    def raise_security_alert(self, group_key, group_name, alert):
        """广告/诈骗只提醒人工，不进入客服答复队列。"""
        kind = alert.get("kind", "ad")
        label = "疑似诈骗" if kind == "scam" else "疑似广告"
        text = str(alert.get("text", "")).strip()
        self.security_alerts.appendleft({**alert, "groupName": group_name, "at": time.time()})
        self.set_status(f"{group_name}：{label}，请人工核实：{text[:36]}")
        rect = self.group_rect(group_key)
        if rect:
            self.halo.alert(rect, kind, f"{label} · 请核实")
        self.show_security_toast(label, group_name, text, kind)
        if self.tray:
            self.tray.notify(f"{group_name} · {label}",
                             f"{text[:90]}\n已跳过自动草稿，请人工核实后再处理。")

    def show_security_toast(self, label, group_name, text, kind):
        if self.security_toast and self.security_toast.winfo_exists():
            self.security_toast.destroy()
        background = "#3d1717" if kind == "scam" else "#281c3c"
        accent = "#ff6b6b" if kind == "scam" else "#c79cff"
        toast = tk.Toplevel(self.root)
        self.security_toast = toast
        toast.overrideredirect(True)
        toast.attributes("-topmost", True)
        frame = tk.Frame(toast, bg=background, highlightbackground=accent, highlightthickness=2)
        frame.pack(fill="both", expand=True)
        tk.Label(frame, text=f"{label} · {group_name}", bg=background, fg=accent,
                 font=("Microsoft YaHei UI", 10, "bold"), anchor="w").pack(fill="x", padx=12, pady=(8, 2))
        tk.Label(frame, text=text[:160] or "请打开群聊核实内容", bg=background, fg="#f4eee8",
                 font=("Microsoft YaHei UI", 9), justify="left", wraplength=340, anchor="w").pack(fill="x", padx=12)
        tk.Label(frame, text="广告/诈骗不会自动生成客服答复，请人工判断。", bg=background, fg="#cdbcbc",
                 font=("Microsoft YaHei UI", 8), anchor="w").pack(fill="x", padx=12, pady=(2, 8))
        toast.update_idletasks()
        width, height = toast.winfo_width(), toast.winfo_height()
        x = max(12, self.root.winfo_screenwidth() - width - 22)
        y = max(12, self.root.winfo_screenheight() - height - 88)
        toast.geometry(f"+{x}+{y}")
        toast.after(9000, lambda: toast.destroy() if toast.winfo_exists() else None)

    def check_unanswered(self):
        """草稿生成后 6 分钟没有看到本群客服回复，提醒人工接手。"""
        now = time.monotonic()
        for card in reversed(list(self.cards.values())):
            if card.answered_at or card.reminded:
                continue
            if now - card.created_at < 360:
                continue
            card.reminded = True
            question = str(card.result.get("question") or card.result.get("reply") or "玩家问题")
            try:
                record_unanswered(runtime_path(), card.name, question, card.case,
                                  int(now - card.created_at))
            except (OSError, ValueError, TypeError):
                pass
            self.set_status(f"{card.name}：6 分钟未回复，请人工接手")
            rect = self.group_rect(card.group_key)
            if rect:
                self.halo.alert(rect, "timeout", "6 分钟未回复 · 请接手")
            if self.tray:
                self.tray.notify(f"{card.name} · 6 分钟未回复",
                                 f"{question[:80]}\n草稿可能已生成但未发出，请人工接手。")
        self.root.after(30000, self.check_unanswered)

    def observe_reply(self, group_key, message, timeline=None):
        # 剪贴板动作本身不能当作已发。只在同一群看见新的本人气泡且正文一致，才单独登记。
        clean_reply = lambda value: re.sub(r"[\W_]+", "", value)
        observed = clean_reply(message.text)
        if len(observed) < 2:
            return
        # 本群出现新的客服发言，视为已有人接手，停止该群最早未回复卡片的倒计时。
        for card in reversed(list(self.cards.values())):
            if card.group_key == group_key and not card.answered_at:
                card.answered_at = time.monotonic()
                break
        # 实时学习“客服回复了哪条玩家消息、怎么回复”。这是低权重样本，不直接当事实结论。
        target = timeline.answer_target(message) if timeline else None
        draft = ""
        matched_copy = None
        for item in reversed(self.copied):
            copied_at, card, snapshot = item
            if time.monotonic() - copied_at > 600:
                break
            if card.group_key == group_key and clean_reply(snapshot.get("reply", "")) == observed:
                matched_copy = item
                draft = str(snapshot.get("reply", ""))
                break
        if not draft:
            for card in reversed(list(self.cards.values())):
                if card.group_key == group_key and card.result.get("modelCompleted"):
                    draft = str(card.result.get("reply", ""))
                    break
        if target:
            try:
                record_reply_observation(runtime_path(), group_key, target["question"], message.text,
                                         sender=message.display or message.sender,
                                         case_id=target.get("case", ""), draft=draft,
                                         confidence=target.get("confidence", 0.0))
                if self.observed:
                    self.observed.reload()
                self.library_pool.submit(ensure_library, runtime_path())
            except (OSError, ValueError, TypeError):
                pass
        if matched_copy:
            _, card, snapshot = matched_copy
            self.copied.remove(matched_copy)
            self.archive_answer(card.case + "-sent-" + uuid4().hex[:8], 1, card.name,
                                {**snapshot, "reply": message.text}, (message.evidence,), "已观察群回复")
            return

    def dismiss(self):
        self.alerts = deque((card for card in self.alerts if card is not self.displayed_card), maxlen=30)
        self.show_panel(entrance=bool(self.alerts))

    def menu(self, event):
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label="查看客服提示", command=self.show_panel)
        if self.cards:
            menu.add_command(label="查看最近草稿", command=lambda: self.show_panel(recent=True))
        if self.archive.open_path.is_file():
            menu.add_command(label="打开问答 Excel", command=lambda: os.startfile(self.archive.open_path))
        if self.archive.open_bug_path.is_file():
            menu.add_command(label="打开源码问题待修复", command=lambda: os.startfile(self.archive.open_bug_path))
        menu.add_separator()
        menu.add_command(label="打开工具库", command=lambda: open_folder("tools"))
        menu.add_command(label="打开知识库", command=lambda: open_folder("knowledge"))
        reply_profile = runtime_path() / "knowledge" / "客服回复样本.md"
        if reply_profile.is_file():
            menu.add_command(label="打开客服回复样本", command=lambda: os.startfile(reply_profile))
        menu.add_command(label="打开 Agent 更新候选", command=lambda: open_folder("updates"))
        menu.add_separator()
        menu.add_command(label="设置", command=self.model_settings)
        if os.environ.get("VOM_FLOAT_UPDATES"):
            menu.add_command(label="应用更新", command=self.update_dialog)
        menu.add_command(label="停止全部读取", command=self.stop_all)
        menu.add_separator()
        menu.add_command(label="退出客服悬浮球", command=self.close)
        menu.tk_popup(event.x_root, event.y_root)

    def update_dialog(self):
        cache = Path(os.environ["VOM_FLOAT_UPDATES"])
        dialog = tk.Toplevel(self.root)
        dialog.title("应用更新")
        dialog.attributes("-topmost", True)
        status = ttk.Label(dialog, padding=(18, 16), width=35)
        status.pack(fill="x")
        buttons = ttk.Frame(dialog, padding=(18, 0, 18, 14))
        buttons.pack(fill="x")

        def request(name):
            try:
                cache.mkdir(parents=True, exist_ok=True)
                (cache / name).touch()
                return True
            except OSError:
                messagebox.showerror("应用更新", "本机暂时无法写入更新目录。", parent=dialog)
                return False

        def restart_now():
            if self.generating or self.pending:
                messagebox.showinfo("应用更新", "当前答复或实测仍在进行，结束后可更新。", parent=dialog)
            elif request("restart.request"):
                self.close()

        ttk.Button(buttons, text="检查更新", command=lambda: request("check.request")).pack(side="left")
        apply = ttk.Button(buttons, text="更新并重启", command=restart_now, state="disabled")
        apply.pack(side="right")

        def refresh():
            if not dialog.winfo_exists():
                return
            try:
                state = json.loads((cache / "status.json").read_text(encoding="utf8"))
            except (OSError, ValueError):
                state = {}
            status.configure(text=state.get("message", "正在连接 GitHub…"))
            apply.configure(state="normal" if state.get("ready") else "disabled")
            dialog.after(700, refresh)

        refresh()

    def open_chat(self):
        if self.chat_panel and self.chat_panel.win.winfo_exists():
            self.chat_panel.win.lift()
            self.chat_panel.win.focus_force()
            return
        self.chat_panel = open_chat(self.root, runtime_path(), self.endpoint, self.token,
                                    self.model_settings)

    def open_updates(self):
        path = pending_path(runtime_path())
        if not path.is_file():
            messagebox.showinfo("Agent 更新候选", "还没有需要沉淀的判断或待升级工具。", parent=self.root)
            return
        try:
            os.startfile(path)
        except OSError as error:
            messagebox.showerror("打不开更新候选", str(error), parent=self.root)

    def model_settings(self):
        if self.settings_dialog and self.settings_dialog.winfo_exists():
            self.settings_dialog.lift()
            self.settings_dialog.focus_set()
            return
        dialog = tk.Toplevel(self.root)
        self.settings_dialog = dialog
        dialog.title("客服助手设置")
        dialog.attributes("-topmost", True)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill="both")
        if self.project:
            self.project_settings(dialog, body)
        ModelSettingsPanel(dialog, body, self.connection_pool, self.set_status, self.model_verification,
                           "模型设置已保存，下一条反馈使用新设置。")

    def project_settings(self, dialog, body):
        ttk.Label(body, text="项目根目录").pack(anchor="w", pady=(0, 5))
        row = ttk.Frame(body)
        row.pack(fill="x")
        location = tk.StringVar(master=dialog)
        entry = ttk.Entry(row, textvariable=location, state="readonly", width=34)
        entry.pack(side="left", fill="x", expand=True)
        feedback = ttk.Label(body, text="正在读取项目设置…", wraplength=350, justify="left")
        feedback.pack(anchor="w", pady=(6, 12))
        ttk.Separator(body).pack(fill="x", pady=(0, 13))

        def fetch(path=None):
            previous = location.get()
            if path is not None:
                if self.generating or self.pending or any(card.chat_busy or
                        (card.result.get("reproduction") or {}).get("state") == "pending" for card in self.cards.values()):
                    feedback.configure(text="当前答复或实测正在进行，结束后可以切换项目。")
                    return
                self.project_changing = True
                feedback.configure(text="正在检查并保存项目目录…")
            browse.state(["disabled"])
            future = self.chat_pool.submit(self.project, path)

            def finish():
                if not future.done():
                    self.root.after(75, finish)
                    return
                if path is not None:
                    self.project_changing = False
                try:
                    state = future.result()
                except (OSError, ValueError):
                    state = {"error": "暂时无法连接本机客服服务，请稍后重试。"}
                if path is not None and state.get("ready") and state.get("root", "").casefold() != previous.casefold():
                    # 原群继续监听；旧项目草稿留在归档，不把它的续答带到新项目。
                    self.project_generation += 1
                    if self.knowledge:
                        self.knowledge.invalidate()
                    for _, timeline in self.groups.values():
                        timeline.open_cases.clear()
                        timeline.shared_questions.clear()
                    self.set_status("项目目录已保存，下一条问题使用新项目源码。")
                self.next_reply()
                if dialog.winfo_exists():
                    if "root" in state:
                        location.set(state["root"])
                        entry.xview_moveto(1)
                    feedback.configure(text=state.get("error") or state.get("message", ""))
                    browse.state(["!disabled"])

            self.root.after(75, finish)

        def choose():
            current = location.get()
            picked = filedialog.askdirectory(parent=dialog, title="选择游戏源码根目录", mustexist=True,
                                             initialdir=current if current and Path(current).is_dir() else None)
            if picked:
                fetch(picked)

        browse = ttk.Button(row, text="选择文件夹…", command=choose)
        browse.pack(side="right", padx=(8, 0))
        fetch()

    def stop_all(self):
        self.groups.clear()
        self.capture_pool.submit(self.probe.screen.keep_captures, set())
        self.resume_groups.clear()
        self.save_bindings()
        self.capture_paused.clear()
        self.alerts.clear()
        self.cards.clear()
        self.unread_updates.clear()
        self.pending.clear()
        self.halo.clear()
        self.set_status("已停止读取所有群。")
        self.record("stopped")
        if self.panel and self.panel.winfo_exists():
            self.show_panel()

    def show_ball(self):
        # 托盘唤回：从隐藏状态恢复置顶球，并重新提交透明图层。
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.presented_orb = None
        self.root.after(40, self.base_ball)
        self.root.after(120, self.ensure_ball)

    def hide_ball(self):
        self.root.withdraw()

    def toggle_ball(self):
        if self.root.winfo_ismapped():
            self.hide_ball()
        else:
            self.show_ball()

    def close(self):
        self.closed = True
        if self.tray:
            self.tray.close()
            self.tray = None
        self.save_bindings()
        self.capture_pool.shutdown(wait=False, cancel_futures=True)
        self.reply_pool.shutdown(wait=False, cancel_futures=True)
        self.chat_pool.shutdown(wait=False, cancel_futures=True)
        self.connection_pool.shutdown(wait=False, cancel_futures=True)
        self.knowledge_pool.shutdown(wait=False, cancel_futures=True)
        self.review_pool.shutdown(wait=False, cancel_futures=True)
        self.library_pool.shutdown(wait=False, cancel_futures=True)
        self.archive_pool.shutdown(wait=False, cancel_futures=False)
        self.halo.close()
        self.ball_alpha.surface.close()
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    portable = getattr(sys, "frozen", False) or os.environ.get("VOM_PORTABLE_RUNTIME") == "1"
    local_peer = None if portable else os.environ.get("VOM_OCR_PEER", "C:/WEIXIN")
    parser.add_argument("--peer", type=Path, default=Path(local_peer) if local_peer else None)
    parser.add_argument("--port", type=int, default=5208)
    parser.add_argument("--probe", help="只核对指定的已打开群窗口，输出识别条数")
    args = parser.parse_args()
    ctypes.windll.user32.SetProcessDPIAware()
    probe = WindowProbe(args.peer)
    if args.probe:
        pairs = probe.screen._candidates((args.probe,))
        if len(pairs) != 1:
            print("没有找到唯一的对应微信群窗口")
            return 1
        hwnd, pid = pairs[0]
        _, name = probe.frame(hwnd, pid, args.probe)
        if not name:
            print("没有识别到群成员数")
            return 1
        from floating_capture import Group
        group = Group(hwnd, pid, args.probe, name)
        rows, latest = probe.read(group)
        print(f"已识别目标群标题和成员数，可见文本 {len(rows)} 条，当前为{'最新' if latest else '历史'}页")
        return 0
    token = os.environ.get("VOM_DESKTOP_KEY", "")
    if len(token) < 32 or not 1024 <= args.port <= 65535:
        raise SystemExit("请用魔之谷客服应用启动悬浮球。")
    try:
        apply_settings(read_settings())
    except (OSError, ValueError, KeyError):
        pass
    root = tk.Tk()
    endpoint = f"http://127.0.0.1:{args.port}"
    knowledge = PlayerKnowledge(runtime_path())
    faq = FAQCache(runtime_path())
    observed = ObservedReplyCache(runtime_path())
    ball = FloatingBall(root, probe, lambda name, update, previous: request_draft(endpoint, token, name, update, previous, knowledge, faq, observed),
                        lambda job: post(endpoint, token, "/desktop/reproduce/status", {"jobId": job}, timeout=3),
                        lambda context, history, question: ask_draft(endpoint, token, context, history, question),
                        lambda path: post(endpoint, token, "/desktop/project", {"root": path}, timeout=6),
                        knowledge, lambda point: review_knowledge(endpoint, token, point), observed)
    ball.endpoint, ball.token = endpoint, token
    ball.tray = TrayIcon(root, VISUALS / "orb-jade.png", runtime_path(),
                         ball.show_ball, ball.hide_ball, ball.toggle_ball,
                         ball.show_panel, ball.model_settings, ball.close,
                         ball.open_chat, ball.open_updates)
    root.protocol("WM_DELETE_WINDOW", ball.close)
    watch_activation(root, ball)
    resume = os.environ.pop("VOM_FLOAT_RESUME_GROUP", "")
    if resume:
        ball.resume_bound_group(resume)
    if os.environ.get("VOM_FLOAT_PROJECT_SETUP") == "1":
        root.after(450, ball.model_settings)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
