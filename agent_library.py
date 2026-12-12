"""把沉淀下来的检索工具、知识和更新候选放到安装目录，便于右键直接查看。"""

from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import urllib.request


LIBRARY = Path(__file__).resolve().parent.parent / "agent-library"
FOLDERS = ("tools", "knowledge", "updates")


def _project_root(runtime):
    try:
        return Path(json.loads((Path(runtime) / "project-settings.json").read_text(encoding="utf8"))["root"])
    except (OSError, ValueError, KeyError, TypeError):
        return Path("D:/QiJiMU")


def _online_version(root):
    try:
        data = json.loads((root / "Latest/Online/Server/.mu-latest.json").read_text(encoding="utf8"))
        return str(data.get("Version", "")), int(data.get("Build", 0) or 0)
    except (OSError, ValueError, TypeError):
        return "", 0


def ensure(runtime):
    """建立安装目录内的资料库，并从运行目录同步最新文件。"""
    for name in FOLDERS:
        (LIBRARY / name).mkdir(parents=True, exist_ok=True)
    sync(runtime)
    return LIBRARY


def sync(runtime):
    runtime = Path(runtime)
    pairs = (
        (runtime / "research-tools", LIBRARY / "tools"),
        (runtime / "knowledge", LIBRARY / "knowledge"),
        (runtime / "updates", LIBRARY / "updates"),
    )
    for source, target in pairs:
        target.mkdir(parents=True, exist_ok=True)
        if not source.is_dir():
            continue
        for item in source.iterdir():
            if not item.is_file() or item.name.startswith("."):
                continue
            try:
                if not (target / item.name).is_file() or item.stat().st_mtime > (target / item.name).stat().st_mtime:
                    shutil.copy2(item, target / item.name)
            except OSError:
                continue
    readme = LIBRARY / "README.md"
    if not readme.is_file():
        readme.write_text(
            "# 魔之谷客服助手 · Agent 资料库\n\n"
            "这是安装目录里的可查看副本。运行中的真实数据仍在客服数据目录，"
            "应用会同步工具、知识缓存和更新候选到这里。\n\n"
            "- `tools/`：沉淀的检索步骤（JSON）\n"
            "- `knowledge/`：知识缓存、答复风格、群问答库\n"
            "- `updates/`：Agent 更新候选，需人工审核后提交 GitHub\n",
            encoding="utf8")


def mark_release(runtime):
    """记录线上包版本；版本变化时标记资料库需要复核。"""
    root = _project_root(runtime)
    version, build = _online_version(root)
    state_path = LIBRARY / "state.json"
    try:
        previous = json.loads(state_path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        previous = {}
    changed = bool(version and previous.get("onlineVersion") and previous.get("onlineVersion") != version)
    state = {
        "onlineVersion": version,
        "onlineBuild": build,
        "reviewRequired": bool(changed or previous.get("reviewRequired")),
        "reviewReason": "线上包版本从 %s 更新到 %s，需重新检索工具和知识。" % (
            previous.get("onlineVersion", ""), version) if changed else previous.get("reviewReason", ""),
        "checkedAt": datetime.now().isoformat(timespec="seconds"),
    }
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf8")
    return state


def status(runtime):
    state = mark_release(runtime)
    counts = {}
    for name in FOLDERS:
        counts[name] = sum(1 for item in (LIBRARY / name).glob("*") if item.is_file())
    return {**state, "counts": counts, "path": str(LIBRARY)}


def open_folder(name):
    target = LIBRARY / name
    target.mkdir(parents=True, exist_ok=True)
    os.startfile(target)


def review_tools(endpoint, token, runtime, timeout=45):
    """版本变化后重跑已沉淀工具，结果写入 tool-review.json，供人工判断是否升级。"""
    state = mark_release(runtime)
    report = {"version": state.get("onlineVersion", ""), "checkedAt": datetime.now().isoformat(timespec="seconds"),
              "tools": {}}
    for path in sorted((LIBRARY / "tools").glob("*.json")):
        identifier = path.stem
        if len(identifier) != 16:
            continue
        body = json.dumps({"action": "run", "id": identifier}).encode("utf8")
        request = urllib.request.Request(endpoint.rstrip("/") + "/desktop/research-tools", data=body,
                                         headers={"Content-Type": "application/json", "X-Desktop-Key": token},
                                         method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.load(response)
            report["tools"][identifier] = {"ok": True, "notes": len(payload) if isinstance(payload, list) else 0}
        except (OSError, ValueError, TypeError) as error:
            report["tools"][identifier] = {"ok": False, "error": str(error)[:160]}
    (LIBRARY / "updates").mkdir(parents=True, exist_ok=True)
    (LIBRARY / "updates" / "tool-review.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8")
    return report
