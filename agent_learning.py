"""客服 Agent 的本地学习台账：沉淀判断、发现待升级工具、生成更新候选。

只写本机数据目录，不提交 Git、不修改项目源码，也不会自动发给玩家。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path


JUDGMENT = re.compile(r"(?:可沉淀|沉淀判断|更新候选)[：:]\s*(.+)")
TOOL = re.compile(r"(?:工具需升级|需升级工具)[：:]\s*(.+)")
WORD = re.compile(r"[\u4e00-\u9fff]{2,}|[A-Za-z][A-Za-z0-9_]{2,}")
STOP = {"请问", "怎么", "如何", "可以", "这个", "那个", "一下", "帮我", "需要", "现在",
        "什么", "为什么", "是不是", "有没有", "能不能", "麻烦", "谢谢", "客服", "玩家"}


def root(runtime: Path) -> Path:
    path = Path(runtime) / "agent-learning"
    path.mkdir(parents=True, exist_ok=True)
    return path


def turns_path(runtime: Path) -> Path:
    return root(runtime) / "turns.jsonl"


def pending_path(runtime: Path) -> Path:
    return Path(runtime) / "updates" / "Agent更新候选.md"


def _read_turns(runtime: Path, limit: int = 600) -> list[dict]:
    path = turns_path(runtime)
    if not path.is_file():
        return []
    rows = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines()[-limit:]:
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                rows.append(value)
    except OSError:
        return []
    return rows


def _append(path: Path, value: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(value, ensure_ascii=False) + "\n")


def _fingerprint(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def _terms(text: str) -> list[str]:
    result = []
    for word in WORD.findall(text or ""):
        if word in STOP or word in result:
            continue
        result.append(word[:24])
        if len(result) >= 6:
            break
    return result


def record_turn(runtime: Path, question: str, result: dict, context: dict | None = None) -> int:
    """记录一轮草稿，并把模型明确标注的沉淀项写入更新候选。"""
    runtime = Path(runtime)
    context = context or {}
    note = str(result.get("note") or "")
    sources = [str(item) for item in (result.get("sources") or [])][:12]
    entry = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "question": (question or "")[:300],
        "kind": result.get("kind", ""),
        "modelCompleted": bool(result.get("modelCompleted")),
        "sources": sources,
        "note": note[:1200],
        "version": str(context.get("version") or "")[:200],
        "evidence": len(context.get("evidence") or []),
    }
    _append(turns_path(runtime), entry)

    candidates = []
    for line in note.splitlines():
        match = JUDGMENT.search(line)
        if match and len(match.group(1).strip()) >= 6:
            candidates.append(("判断", match.group(1).strip()[:400]))
        match = TOOL.search(line)
        if match and len(match.group(1).strip()) >= 4:
            candidates.append(("工具", match.group(1).strip()[:400]))
    for kind, text in candidates:
        _append(root(runtime) / "pending.jsonl", {
            "at": entry["at"], "type": kind, "text": text,
            "question": entry["question"], "sources": sources,
            "id": _fingerprint(kind, text, entry["question"]),
        })

    # 同一类问题连续出现三次仍未解决时，提示补知识或补工具；这是启发式，不替代人工判断。
    rows = _read_turns(runtime)
    unresolved = {}
    for row in rows[-120:]:
        if row.get("kind") not in ("ask", "error"):
            continue
        for term in _terms(str(row.get("question") or "")):
            unresolved.setdefault(term, set()).add(row.get("question", ""))
    for term, questions in unresolved.items():
        if len(questions) >= 3:
            text = f"高频未解决：{term}（近 {len(questions)} 个问法仍未形成可复制答复）"
            _append(root(runtime) / "pending.jsonl", {
                "at": entry["at"], "type": "高频", "text": text,
                "question": term, "sources": [],
                "id": _fingerprint("高频", term, entry["at"][:10]),
            })

    write_pending(runtime)
    return len(candidates)


def write_pending(runtime: Path) -> Path:
    runtime = Path(runtime)
    path = pending_path(runtime)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    source = root(runtime) / "pending.jsonl"
    if source.is_file():
        seen = set()
        for line in source.read_text(encoding="utf-8").splitlines()[-500:]:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            key = row.get("id") or _fingerprint(str(row.get("type")), str(row.get("text")))
            if key in seen:
                continue
            seen.add(key)
            rows.append(row)
    judgments = [row for row in rows if row.get("type") == "判断"][-60:]
    tools = [row for row in rows if row.get("type") == "工具"][-40:]
    frequent = [row for row in rows if row.get("type") == "高频"][-20:]

    lines = [
        "# Agent 更新候选",
        "",
        f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
        "> 这些内容来自本机 Agent 的查证记录，只是候选项，不会自动提交 GitHub。",
        "> 需要人工确认：判断是否成立、是否要写进提示词/知识库，以及对应工具是否真的需要升级。",
        "",
        f"## 可沉淀判断（{len(judgments)}）",
        "",
    ]
    if not judgments:
        lines.append("暂无。")
    for row in judgments:
        lines.append(f"- {row.get('text', '')}")
        if row.get("question"):
            lines.append(f"  - 来源问题：{str(row['question'])[:180]}")
    lines += ["", f"## 待升级工具（{len(tools)}）", ""]
    if not tools:
        lines.append("暂无。")
    for row in tools:
        lines.append(f"- {row.get('text', '')}")
        if row.get("question"):
            lines.append(f"  - 触发问题：{str(row['question'])[:180]}")
    lines += ["", f"## 高频未解决（{len(frequent)}）", ""]
    if not frequent:
        lines.append("暂无。")
    for row in frequent:
        lines.append(f"- {row.get('text', '')}")
    lines += ["", "## 更新前检查", "",
              "1. 对照当前版本源码/配置复核判断，不把单次回答当成规则。",
              "2. 需要改提示词、知识库或工具时，先在本机改并复测。",
              "3. 只有你明确同意后，才提交或推送到 GitHub。", ""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def pending_count(runtime: Path) -> int:
    source = root(Path(runtime)) / "pending.jsonl"
    if not source.is_file():
        return 0
    ids = set()
    for line in source.read_text(encoding="utf-8").splitlines()[-500:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("id"):
            ids.add(row["id"])
    return len(ids)
