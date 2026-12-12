"""群问答库的轻量缓存：只按原问题精确命中，避免把相似问题当成同一结论。"""

from pathlib import Path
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
