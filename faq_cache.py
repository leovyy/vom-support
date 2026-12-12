"""群问答库的轻量缓存：只按原问题精确命中，避免把相似问题当成同一结论。"""

from pathlib import Path
import json
import re
import unicodedata


QUESTION = re.compile(r"^\*\*问[：:]\s*(.+?)\*\*\s*$")
ANSWER = re.compile(r"^答[：:]\s*(.*)$")


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().strip(" ?？！!。\t").split())


class FAQCache:
    def __init__(self, runtime):
        self.path = Path(runtime) / "knowledge/魔之谷先锋测试群_知识问答库.md"
        self.rows = {}
        self.load()

    def load(self):
        try:
            lines = self.path.read_text(encoding="utf8").splitlines()
        except OSError:
            return
        question = None
        answer = []
        for line in lines + ["**问：__end__**"]:
            match = QUESTION.match(line.strip())
            if match:
                if question and answer:
                    self.rows[normalized(question)] = {
                        "question": question, "answer": "\n".join(answer).strip()}
                question, answer = match[1].strip(), []
                continue
            found = ANSWER.match(line.strip())
            if found and question:
                answer.append(found[1].strip())
            elif answer and line.strip() and not line.startswith("#"):
                answer.append(line.strip())

    def hit(self, text):
        if not self.rows or len(text) > 160:
            return None
        row = self.rows.get(normalized(text))
        if not row or not 8 <= len(row["answer"]) <= 600:
            return None
        return dict(kind="reply", question=text, reply=row["answer"],
                    version="群问答库 · 2026-12-12",
                    note="命中《魔之谷先锋测试群_知识问答库》；这是群内答复沉淀，未做本轮线上专项复现，版本和数值需按线上核实。",
                    sources=["魔之谷先锋测试群_知识问答库.md"], modelCompleted=True,
                    modelMode="knowledge", knowledgeHit=True, cacheValidatedScope=False)


class ObservedReplyCache:
    """从真实客服回复中提炼的低权重快速路径。

    只有同一问题出现至少两次、且答复稳定时才直接命中；单次观察只作为模型参考，
    避免把客服的一次口误固化成知识。
    """

    def __init__(self, runtime):
        self.path = Path(runtime) / "agent-learning/observed-replies.jsonl"
        self.rows = {}
        self.load()

    def load(self):
        self.rows = {}
        if not self.path.is_file():
            return
        try:
            lines = self.path.read_text(encoding="utf8").splitlines()[-600:]
        except OSError:
            return
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or not row.get("question") or not row.get("reply"):
                continue
            key = normalized(str(row["question"]))
            if key:
                self.rows.setdefault(key, []).append(row)

    def hit(self, text):
        if len(text) > 160:
            return None
        rows = self.rows.get(normalized(text), [])
        if len(rows) < 2:
            return None
        replies = []
        for row in rows:
            value = normalized(str(row.get("reply") or ""))
            if len(value) >= 8 and not any(
                    len(value) and len(old) and
                    (value in old or old in value) for old in replies):
                replies.append(value)
        if len(replies) != 1:
            return None
        latest = max(rows, key=lambda row: str(row.get("at") or ""))
        answer = str(latest.get("reply") or "").strip()
        if not 8 <= len(answer) <= 600:
            return None
        return dict(kind="reply", question=text, reply=answer,
                    version="客服实际回复样本 · 待版本复核",
                    note="命中本机观察到的客服回复样本（同一问题至少两次）；这是回复风格/候选答复，"
                         "不是本轮源码或线上复现证据，涉及数值和版本时仍需核对。",
                    sources=["客服回复样本.md"], modelCompleted=True,
                    modelMode="observed", knowledgeHit=True, observedHit=True,
                    cacheValidatedScope=False)

    def examples(self, text, limit=4):
        if len(text) > 200:
            return []
        key = normalized(text)
        scored = []
        for other, rows in self.rows.items():
            if not other:
                continue
            score = 1.0 if other == key else 0.0
            if not score and (other in key or key in other):
                score = 0.72
            if score >= 0.55:
                scored.append((score, rows))
        scored.sort(key=lambda item: max(str(row.get("at") or "") for row in item[1]), reverse=True)
        result = []
        for score, rows in scored[:limit]:
            latest = max(rows, key=lambda row: str(row.get("at") or ""))
            result.append({**latest, "match": round(score, 2)})
        return result
