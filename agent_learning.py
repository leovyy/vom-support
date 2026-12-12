"""客服 Agent 的本地学习台账：沉淀判断、发现待升级工具、生成更新候选。

只写本机数据目录，不提交 Git、不修改项目源码，也不会自动发给玩家。
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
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


# ---------------------------------------------------------------------------
# 实时客服回复样本：客服实际回复哪条玩家消息、怎么回复，作为低权重的风格样本。
# 这些样本不是源码证据，不能直接冒充“已核实答案”；只有重复稳定后才进入快速路径。
# ---------------------------------------------------------------------------

REPLY_PRIVATE = re.compile(
    r"密码|验证码|订单号|身份证|银行卡|角色名|账号|手机号|1[3-9]\d{9}|\d{17}[0-9Xx]")
REPLY_CATEGORY = re.compile(
    r"下载|官网|平台|职业|区服|开服|充值|到账|职业|技能|装备|套装|掉落|概率|"
    r"活动|礼包|更新|公告|下载|登录|报错|闪退|卡顿|掉线|无法|修复", re.I)


def observed_path(runtime: Path) -> Path:
    return root(Path(runtime)) / "observed-replies.jsonl"


def unanswered_path(runtime: Path) -> Path:
    return root(Path(runtime)) / "unanswered.jsonl"


def reply_profile_path(runtime: Path) -> Path:
    return Path(runtime) / "knowledge" / "客服回复样本.md"


def _clean(value: str, limit: int) -> str:
    value = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or ""))).strip()
    return value[:limit]


def _norm(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value or "").casefold().strip(" ?？！!。\t").split())


def _reply_rows(runtime: Path, limit: int = 600) -> list[dict]:
    path = observed_path(runtime)
    if not path.is_file():
        return []
    rows = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines()[-limit:]:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("question") and row.get("reply"):
                rows.append(row)
    except OSError:
        return []
    return rows


def _similarity(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, _norm(left), _norm(right)).ratio()


def record_reply_observation(runtime: Path, group: str, question: str, reply: str,
                             sender: str = "", case_id: str = "", draft: str = "",
                             category: str = "", confidence: float = 0.0) -> dict | None:
    """记录“客服回复了哪条玩家消息、怎么回复”。

    只写本机学习台账，不自动发群、不自动改源码。回复与已知草稿高度一致时标记为
    matchedDraft；不同则保留差异，供后续人工复核和工具/提示词升级。
    """
    runtime = Path(runtime)
    question, reply = _clean(question, 500), _clean(reply, 1200)
    if len(question) < 4 or len(reply) < 4 or REPLY_PRIVATE.search(question + reply):
        return None
    normalized_question, normalized_reply = _norm(question), _norm(reply)
    if len(normalized_question) < 4 or len(normalized_reply) < 4:
        return None
    path = observed_path(runtime)
    identifier = _fingerprint(normalized_question, normalized_reply, str(group))
    similarity = _similarity(reply, draft)
    entry = {
        "id": identifier,
        "at": datetime.now().isoformat(timespec="seconds"),
        "group": _clean(group, 120),
        "question": question,
        "reply": reply,
        "sender": _clean(sender, 80),
        "case": _clean(case_id, 40),
        "draftSimilarity": round(similarity, 3),
        "matchedDraft": bool(draft and similarity >= 0.82),
        "category": _clean(category or (REPLY_CATEGORY.search(question).group(0)
                                        if REPLY_CATEGORY.search(question) else "其他"), 40),
        "confidence": round(max(0.0, min(1.0, float(confidence or 0.0))), 2),
    }
    _append(path, entry)
    write_reply_profile(runtime)
    return entry


def record_unanswered(runtime: Path, group: str, question: str, case_id: str = "", age: int = 0):
    """记录超时未回复的玩家消息，和“客服实际回复样本”分开，避免把未答当成答案。"""
    question = _clean(question, 500)
    if len(question) < 4 or REPLY_PRIVATE.search(question):
        return
    _append(unanswered_path(runtime), {
        "at": datetime.now().isoformat(timespec="seconds"),
        "group": _clean(group, 120),
        "question": question,
        "case": _clean(case_id, 40),
        "ageSeconds": int(age or 0),
    })
    write_reply_profile(runtime)


def observed_examples(runtime: Path, text: str, limit: int = 4) -> list[dict]:
    """给模型少量相似的历史客服回复作为风格参考，不作为事实证据。"""
    key = _norm(text)
    if len(key) < 4:
        return []
    rows = _reply_rows(runtime, 400)
    scored = []
    for row in rows:
        other = _norm(str(row.get("question") or ""))
        if not other:
            continue
        score = 1.0 if other == key else _similarity(key, other)
        if other in key or key in other:
            score = max(score, 0.72)
        if score >= 0.55:
            scored.append((score, row))
    scored.sort(key=lambda item: (item[0], item[1].get("at", "")), reverse=True)
    result, seen = [], set()
    for score, row in scored:
        signature = (row.get("question"), row.get("reply"))
        if signature in seen:
            continue
        seen.add(signature)
        result.append({**row, "match": round(score, 2)})
        if len(result) >= limit:
            break
    return result


def write_reply_profile(runtime: Path) -> Path:
    """把观察台账压成可读样本；仅作风格/问答候选，不替代源码核对。"""
    runtime = Path(runtime)
    rows = _reply_rows(runtime, 600)
    grouped: dict[str, dict] = {}
    for row in rows:
        key = _norm(str(row.get("question") or ""))
        if not key:
            continue
        item = grouped.setdefault(key, {"question": row["question"], "replies": [], "count": 0,
                                        "category": row.get("category", "其他"), "last": ""})
        item["count"] += 1
        item["last"] = max(item["last"], str(row.get("at") or ""))
        if not any(_similarity(row["reply"], old["reply"]) >= 0.88 for old in item["replies"]):
            item["replies"].append({"reply": row["reply"], "at": row.get("at", ""),
                                    "sender": row.get("sender", ""), "matchedDraft": row.get("matchedDraft", False)})
    ordered = sorted(grouped.values(), key=lambda item: (item["count"], item["last"]), reverse=True)[:40]
    path = reply_profile_path(runtime)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# 客服回复样本",
        "",
        "> 从群聊中实时观察到的“玩家问题 → 客服实际回复”样本，只在本机沉淀。",
        "> 这些是风格和候选答复，不是本轮源码/版本证据；不能直接当成“已复现”。",
        f"> 更新时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}；样本数：{len(rows)}",
        "",
    ]
    if not ordered:
        lines.append("暂无观察样本。")
    for item in ordered:
        lines += [f"## {item['question']}", "",
                  f"- 分类：{item['category']}；出现：{item['count']} 次；最近：{item['last'] or '—'}"]
        for reply in item["replies"][:3]:
            lines.append(f"- 客服回复：{reply['reply']}")
            if reply.get("matchedDraft"):
                lines.append("  - 与已生成草稿高度一致")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
