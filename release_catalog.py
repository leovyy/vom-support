"""只读识别线上发布槽的版本、包签名和对应 SVN 源码树。

线上玩家包和线上服务端不是同一个构建批次；客服答复、源码检索和复现必须
分别使用各自的版本，不能用当前工作区的 HEAD 冒充线上版本。本模块只读
`Latest/Online/*/.mu-latest.json` 和 SVN 日志，不写项目、不启动游戏。
"""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any


SLOTS = (
    ("windows", "Latest/Online/Windows"),
    ("server", "Latest/Online/Server"),
)

# 仅在 SVN 日志不可用或发布提交说明被改写时使用；日志可读时优先使用日志。
KNOWN_SOURCE_REVISIONS = {
    ("windows", "2026.11.25", "2026112501"): ("897", "r897（提交 r904 发布说明）"),
    ("server", "2026.11.8-online.2", "2026110802"): ("411", "r408 + r410 + r411（提交 r414 发布说明）"),
}

VERSION = re.compile(r"^(?P<version>[0-9]{4}\.[0-9]{1,2}\.[0-9]{1,2}(?:-[a-z0-9.]+)?)$")
BUILD = re.compile(r"^[0-9]{8,12}$")
COMMIT_REVISION = re.compile(r"\bSVN\s*r(?P<revision>[0-9]{2,8})\b", re.IGNORECASE)
SOURCE_REVISION = re.compile(r"(?<![0-9A-Za-z])r(?P<revision>[0-9]{2,8})(?![0-9A-Za-z])")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _digest(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            from hashlib import file_digest
            return file_digest(stream, "sha256").hexdigest()
    except OSError:
        return ""


def _run_svn(root: Path, *args: str, timeout: int = 18) -> str:
    if not (root / ".svn").is_dir():
        return ""
    try:
        completed = subprocess.run(
            ["svn", *args], capture_output=True, timeout=timeout,
            encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return ""
    return completed.stdout if completed.returncode == 0 else ""


def _log_entries(root: Path, relative: str) -> list[dict]:
    raw = _run_svn(root, "log", str(root / relative), "-l", "12", "--xml")
    if not raw.strip():
        return []
    try:
        import xml.etree.ElementTree as ET
        document = ET.fromstring(raw)
    except (ET.ParseError, ValueError):
        return []
    entries = []
    for row in document.findall("logentry"):
        message = "".join(row.find("msg").itertext()) if row.find("msg") is not None else ""
        entries.append({
            "revision": (row.get("revision") or "").strip(),
            "author": (row.findtext("author") or "").strip(),
            "date": (row.findtext("date") or "").strip(),
            "message": message.strip(),
        })
    return entries


def _revision_candidates(message: str) -> list[int]:
    """从发布说明中提取源码修订，忽略年份/构建号等非 rNN 数字。"""
    if not message:
        return []
    values = [int(match.group("revision")) for match in SOURCE_REVISION.finditer(message)]
    # 发布说明通常明确写“SVN r897”或“r408 + r411”；只保留 2–8 位且不像年份的值。
    return sorted({value for value in values if 1 <= value <= 99_999_999 and value not in (2026,)})


def _source_mapping(root: Path, relative: str, key: str, version: str, build: str) -> dict:
    known = KNOWN_SOURCE_REVISIONS.get((key, version, build))
    entries = _log_entries(root, relative)
    entry = entries[0] if entries else {}
    message = str(entry.get("message") or "")
    explicit = [int(match.group("revision")) for match in COMMIT_REVISION.finditer(message)]
    candidates = explicit or _revision_candidates(message)
    try:
        package_commit = int(entry.get("revision") or 0)
    except ValueError:
        package_commit = 0
    if package_commit:
        candidates = [value for value in candidates if value <= package_commit]
    # r408 + r411 这样的说明取最高树快照；r411 已包含此前的 r408/r410。
    checkout = max(candidates) if candidates else (int(known[0]) if known else 0)
    if explicit:
        basis = f"SVN 发布提交 r{entry.get('revision', '')} 明确写源码 r{explicit[0]}"
        mapping_source = "svn-commit-message"
    elif candidates:
        basis = f"SVN 发布提交 r{entry.get('revision', '')} 写源码 " + " + ".join(
            f"r{value}" for value in candidates)
        mapping_source = "svn-commit-message"
    elif known:
        basis = known[1]
        mapping_source = "built-in-known-map"
    else:
        basis = "未找到发布提交中的源码修订说明"
        mapping_source = "unresolved"
    return {
        "sourceRevision": str(checkout) if checkout else "",
        "sourceTreeRevision": str(checkout) if checkout else "",
        "sourceRevisionText": " + ".join(f"r{value}" for value in candidates) if candidates else (
            f"r{checkout}" if checkout else ""),
        "sourceBasis": basis,
        "mappingSource": mapping_source,
        "packageCommitRevision": str(entry.get("revision") or ""),
        "packageCommitDate": str(entry.get("date") or ""),
        "packageCommitMessage": message[:1200],
    }


def _slot_record(root: Path, key: str, relative: str) -> dict:
    folder = root / relative
    manifest_path = folder / ".mu-latest.json"
    raw = {}
    try:
        raw = _read_json(manifest_path)
    except (OSError, ValueError, TypeError):
        pass
    version = str(raw.get("Version") or "")
    build = str(raw.get("Build") or "")
    manifest_sha = _digest(manifest_path)
    app_identity = next(folder.glob("*/app-identity.json"), None)
    identity = {}
    if app_identity:
        try:
            identity = _read_json(app_identity)
        except (OSError, ValueError, TypeError):
            identity = {}
    exe = next(folder.glob("*/[!.]*.exe"), None)
    identity_sha = _digest(app_identity) if app_identity else ""
    executable_sha = _digest(exe) if exe else ""
    mapping = _source_mapping(root, relative, key, version, build)
    # 包签名用发布清单原文哈希表示；它能把本地槽位和答复证据绑定到同一份清单，
    # 但不是服务端私钥签名，不能称为线上运行证明。
    signature = sha256(
        f"vom-online-slot-v1|{key}|{version}|{build}|{manifest_sha}|{identity_sha}|{executable_sha}".encode()
    ).hexdigest() if manifest_sha else ""
    record = {
        "slot": relative,
        "key": key,
        "version": version,
        "build": build,
        "record": str(raw.get("Record") or ""),
        "fileCount": len(raw.get("Files") or []),
        "manifestPath": str(manifest_path),
        "manifestSha256": manifest_sha,
        "identityPath": str(app_identity or ""),
        "identitySha256": identity_sha,
        "identityVersion": str(identity.get("version") or ""),
        "identityBuild": str(identity.get("build") or ""),
        "executablePath": str(exe or ""),
        "executableSha256": executable_sha,
        "packageSignature": signature,
    }
    record.update(mapping)
    return record


def inspect(root: Path) -> dict:
    root = Path(root).resolve()
    records = {key: _slot_record(root, key, relative) for key, relative in SLOTS}
    windows, server = records["windows"], records["server"]
    mapped = bool(windows.get("sourceRevision") and server.get("sourceRevision"))
    return {
        "schemaVersion": 1,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "root": str(root),
        "windows": windows,
        "server": server,
        "onlineSourceMapped": mapped,
        "onlineVersion": " · ".join(
            part for part in (
                f"Windows {windows['version']}/{windows['build']}" if windows["version"] else "",
                f"Server {server['version']}/{server['build']}" if server["version"] else "",
            ) if part),
        "sourceRevisions": {
            "windows": windows.get("sourceRevision", ""),
            "server": server.get("sourceRevision", ""),
        },
        "packageSignatures": {
            "windows": windows.get("packageSignature", ""),
            "server": server.get("packageSignature", ""),
        },
    }


def cache_path(runtime: Path) -> Path:
    return Path(runtime) / "knowledge" / "online-release-map.json"


def load_or_inspect(root: Path, runtime: Path, max_age: float = 300.0) -> dict:
    """优先使用新鲜缓存；清单或 SVN 日志发生变化时重新读取。"""
    root = Path(root).resolve()
    runtime = Path(runtime)
    target = cache_path(runtime)
    try:
        cached = _read_json(target)
        age = datetime.now(timezone.utc).timestamp() - float(cached.get("_cachedAt", 0))
        if (cached.get("root") == str(root) and age <= max_age and
                cached.get("windows", {}).get("manifestPath") and
                cached.get("server", {}).get("manifestPath")):
            if not (runtime / "knowledge" / "线上版本与源码映射.md").is_file():
                _write_markdown(cached, runtime)
            return cached
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    result = inspect(root)
    result["_cachedAt"] = datetime.now(timezone.utc).timestamp()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(target)
        _write_markdown(result, runtime)
    except OSError:
        pass
    return result


def public_view(release: dict) -> dict:
    """去掉发布说明正文，只暴露客服界面和模型需要的字段。"""
    def compact(row):
        return {key: row.get(key, "") for key in (
            "version", "build", "sourceRevision", "sourceRevisionText", "sourceBasis",
            "sourceTreeRevision", "mappingSource", "packageSignature", "manifestSha256", "identitySha256",
            "packageCommitRevision", "record",
        )}

    return {
        "onlineVersion": release.get("onlineVersion", ""),
        "onlineSourceMapped": bool(release.get("onlineSourceMapped")),
        "windows": compact(release.get("windows", {})),
        "server": compact(release.get("server", {})),
        "sourceRevisions": release.get("sourceRevisions", {}),
        "packageSignatures": release.get("packageSignatures", {}),
    }


def _write_markdown(release: dict, runtime: Path) -> Path:
    target = Path(runtime) / "knowledge" / "线上版本与源码映射.md"
    rows = []
    for label, key in (("Windows 玩家包", "windows"), ("Server 服务端包", "server")):
        row = release.get(key, {})
        rows.append(
            f"## {label}\n\n"
            f"- 线上版本：`{row.get('version', '')}` / `{row.get('build', '')}`\n"
            f"- 源码 revision：`{row.get('sourceRevisionText', '')}`（树快照 r{row.get('sourceRevision', '')}）\n"
            f"- 包签名：`{row.get('packageSignature', '')}`\n"
            f"- 发布提交：r{row.get('packageCommitRevision', '')}\n"
            f"- 判定依据：{row.get('sourceBasis', '')}\n")
    text = ("# 线上版本与 SVN 源码映射\n\n"
            "> 由客服助手只读生成；Windows 玩家包和 Server 包可能不是同一批次，"
            "回答时必须分别引用，不能用当前工作区 HEAD 冒充线上版本。\n\n" + "\n".join(rows))
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(target)
    except OSError:
        pass
    return target


def write_markdown(root: Path, runtime: Path) -> Path:
    """把映射写进客服知识目录，右键“打开知识库”可见。"""
    return _write_markdown(load_or_inspect(Path(root), Path(runtime)), Path(runtime))

