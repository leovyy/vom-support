"""悬浮球答复卡的阅读、依据和问答界面。"""

import tkinter as tk
from tkinter import ttk
import unicodedata


FONT = "Microsoft YaHei UI"


def paragraphs(text, width):
    return sum(max(1, (sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in line) + width - 1) // width)
               for line in str(text).split("\n"))


class DraftPanel:
    def __init__(self, area, palette, card, copy, dismiss, ask, expanded, compact=False):
        self.colors, self.card = palette, card
        self.ask_callback = ask
        self.expanded = expanded
        self.paper = palette["paper"]
        ink = palette["ink"]
        top = tk.Frame(area, bg=self.paper)
        top.pack(fill="x", pady=(0, 11))
        self.label(top, "客服答复", 14, True).pack(side="left")
        self.label(top, "群聊", 9, color="accent").pack(side="right")
        self.status = self.label(area, card.name[:75], 9, color="muted")
        self.status.pack(fill="x")
        self.people = self.label(area, "", 12, True, color="accent")
        self.people.pack(fill="x", pady=(11, 4))
        self.question = self.label(area, "", 11, True)
        self.question.pack(fill="x", pady=(0, 12))
        answer_box = tk.Frame(area, bg=palette["answer"], highlightbackground=palette["border"], highlightthickness=1)
        answer_box.pack(fill="x")
        self.label(answer_box, "可复制答复", 9, True, color="accent", surface="answer").pack(fill="x", padx=11, pady=(9, 3))
        self.answer = tk.Text(answer_box, width=42, height=3, font=(FONT, 11), wrap="word", padx=11, pady=5,
                              bg=palette["answer"], fg=ink, bd=0, highlightthickness=0, cursor="arrow", state="disabled")
        self.answer.pack(fill="x", padx=(0, 5), pady=(0, 7))
        actions = tk.Frame(area, bg=self.paper)
        actions.pack(fill="x", pady=(12, 0))
        self.button(actions, "复制答复", lambda: copy(card.result.get("reply", "")), primary=True).pack(side="left")
        self.toggle_button = self.button(actions, "展开依据 ▾", self.toggle)
        self.toggle_button.pack(side="left", padx=(7, 0))
        self.read_button = self.button(actions, "关闭" if compact else "已阅", dismiss)
        self.read_button.pack(side="right")
        self.drawer = tk.Frame(area, bg=self.paper)
        tk.Frame(self.drawer, bg=palette["border"], height=1).pack(fill="x", pady=(11, 9))
        self.label(self.drawer, "回答依据", 10, True).pack(fill="x", pady=(0, 4))
        self.basis = self.reading_box(self.drawer, 7)
        self.label(self.drawer, "问模型", 10, True).pack(fill="x", pady=(10, 4))
        self.chat = self.reading_box(self.drawer, 4)
        composer = tk.Frame(self.drawer, bg=self.paper)
        composer.pack(fill="x", pady=(7, 0))
        self.prompt = ttk.Entry(composer, font=(FONT, 10))
        self.prompt.pack(side="left", expand=True, fill="x", ipady=4)
        self.prompt.bind("<Return>", self.submit)
        self.send = self.button(composer, "提问", self.submit, primary=True)
        self.send.pack(side="right", padx=(6, 0))

    def label(self, master, text, size, bold=False, color="ink", surface="paper"):
        return tk.Label(master, text=text, anchor="w", justify="left", wraplength=376,
                        bg=self.colors[surface], fg=self.colors[color], font=(FONT, size, "bold" if bold else "normal"))

    def button(self, master, text, action, primary=False):
        color = self.colors["accent" if primary else "surface"]
        return tk.Button(master, text=text, cursor="hand2", font=(FONT, 9, "bold"), command=action,
                         padx=12, pady=5, bd=0, relief="flat", bg=color, activebackground=self.colors["border"],
                         fg="white" if primary else self.colors["ink"], activeforeground=self.colors["ink"],
                         highlightthickness=1, highlightcolor=self.colors["gold"], highlightbackground=color)

    def reading_box(self, master, height):
        frame = tk.Frame(master, bg=self.colors["surface"], highlightthickness=1, highlightbackground=self.colors["border"])
        frame.pack(fill="x")
        bar = ttk.Scrollbar(frame, orient="vertical")
        bar.pack(side="right", fill="y")
        text = tk.Text(frame, height=height, width=46, padx=8, pady=6, bd=0, highlightthickness=0,
                       font=(FONT, 9), wrap="word", state="disabled", yscrollcommand=bar.set,
                       bg=self.colors["surface"], fg=self.colors["ink"])
        text.pack(side="left", fill="both", expand=True)
        bar.configure(command=text.yview)
        return text

    def toggle(self):
        if self.drawer.winfo_manager():
            self.drawer.pack_forget()
            self.toggle_button.configure(text="展开依据 ▾")
        else:
            self.drawer.pack(fill="x")
            self.toggle_button.configure(text="收起依据 ▴")
            self.expanded()

    def submit(self, _=None):
        question = self.prompt.get().strip()
        if question and not self.card.chat_busy and self.ask_callback(self.card, question[:700]):
            self.prompt.delete(0, "end")
            self.render_chat()
        return "break"

    @staticmethod
    def put(widget, value, end=False):
        old = widget.yview()[0]
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value)
        widget.configure(state="disabled")
        if end:
            widget.see("end")
        else:
            widget.yview_moveto(old)

    def render_chat(self):
        lines = [f"客服  {item['question']}\n模型  {item.get('answer') or '查证中…'}" for item in self.card.chat]
        self.put(self.chat, "\n\n".join(lines) or "可追问依据、区服版本或复现步骤。", end=True)
        self.send.configure(state="disabled" if self.card.chat_busy else "normal")

    def render(self):
        result = self.card.result
        question = result.get("question", "")
        supplement = result.get("supplement", "")
        self.people.configure(text="、".join(result.get("people") or ["昵称待核对"])[:75])
        self.question.configure(text=question[:211] + ("…" if len(question) > 211 else "") +
                                ("\n补充  " + supplement[:110] if supplement else ""))
        reply = result.get("reply", "")
        self.answer.configure(height=max(2, min(6, paragraphs(reply, 46))))
        self.put(self.answer, reply)
        reproduction = result.get("reproduction") or {}
        status = {"Succeeded": "专项通过", "Failed": "专项未通过", "Unknown": "结果待核对", "pending": "执行中",
                  "unavailable": "管线暂不可用", "version-unavailable": "没有匹配玩家包"}.get(reproduction.get("state"), "")
        sections = [result.get("version", ""), result.get("note", "")]
        if status:
            sections.append(" · ".join(filter(None, ("玩家包实测", reproduction.get("playerRelease"), status,
                                                     reproduction.get("coverage"), reproduction.get("jobId")))))
        if len(question) > 211:
            sections.append("完整问题  " + question)
        if result.get("ocrAmbiguous"):
            sections.append("识字待核对  " + (result.get("ocrAlternate") or "请看聊天截图"))
        for source in result.get("sourceDetails") or []:
            sections.append("\n".join(filter(None, (source.get("title"), source.get("basis"), source.get("text")))))
        if not result.get("sourceDetails"):
            sections.extend(result.get("sources") or [])
        self.put(self.basis, "\n\n".join(s for s in sections if s) or "暂无可核对依据。")
        self.render_chat()
