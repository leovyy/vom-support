"""把线上发布槽对应到独立 SVN 源码树，并可运行该版本的专项回归。

这里的原则是“回退源码版本”而不是把当前工作区说成线上版本：
- 先从 release_catalog 取得线上包签名和源码 revision；
- 用 `svn export -r <revision>` 建立只读副本，不切换用户工作区；
- 只有专项测试确实在副本上运行并通过，才产生可引用的回执。
"""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from release_catalog import load_or_inspect, public_view


CACHE_VERSION = 1
CLIENT_EXPORT_PATHS = (
    "PoooMu_C",
    "Shared",
    "Tests/BuffDurationClientRegression",
    "PoooMu_Server/src",
    "GameConfig/S_Config",
    "Environment/NuGet",
    "launcher",
    "docs/功能更新记录/条目",
)
SERVER_EXPORT_PATHS = ("PoooMu_Server/src", "GameConfig/S_Config")
EXPORT_PATHS = tuple(dict.fromkeys(CLIENT_EXPORT_PATHS + SERVER_EXPORT_PATHS))
CHECK_PROJECTS = {
    "PlayerBuffDuration": "Tests/BuffDurationClientRegression/BuffDurationClientRegression.csproj",
}
_LOCK = threading.Lock()


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _run(command: list[str], cwd: Path, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(command, cwd=str(cwd), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout,
                          env={**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1"})


def _dotnet_executable(root: Path) -> str:
    """优先使用项目固定 SDK；全局 dotnet 可能只有运行时没有 SDK。"""
    candidates = [
        os.environ.get("VOM_DOTNET", ""),
        str(root / "Environment/Development/Tools/dotnet/dotnet.exe"),
        shutil.which("dotnet") or "",
    ]
    for candidate in candidates:
        if not candidate or not Path(candidate).is_file():
            continue
        try:
            completed = _run([candidate, "--list-sdks"], root, 10)
            if completed.returncode == 0 and completed.stdout.strip():
                return candidate
        except (OSError, subprocess.SubprocessError):
            continue
    return ""


def _svn_url(root: Path) -> str:
    try:
        completed = _run(["svn", "info", str(root)], root, 15)
        for line in completed.stdout.splitlines():
            if line.lower().startswith("url:"):
                return line.split(":", 1)[1].strip().rstrip("/")
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _valid_tree(path: Path) -> bool:
    return all((path / item).exists() for item in EXPORT_PATHS)


def _repo_url(base: str, relative: str) -> str:
    # svn 客户端在 Windows 控制台会把中文参数按 ANSI 解释；统一用 UTF-8 百分号编码的 URL。
    return f"{base}/{quote(relative, safe='/')}"


def _marker(cache: Path) -> dict:
    try:
        return _read_json(cache / ".revision.json")
    except (OSError, ValueError, TypeError):
        return {}


def _cache_root(runtime: Path) -> Path:
    return Path(runtime) / "source-revisions"


def _prune(runtime: Path, keep: Path) -> None:
    """只保留最近的线上源码副本，避免 1GB 级目录无限增长。"""
    try:
        root = _cache_root(runtime)
        dirs = [path for path in root.iterdir() if path.is_dir() and
                re.fullmatch(r"r[0-9]{1,8}(?:-s[0-9]{1,8})?", path.name) and path != keep]
        dirs.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        for path in dirs[2:]:
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        pass


def _cache_name(revision: str, server_revision: str = "") -> str:
    return f"r{revision}" + (f"-s{server_revision}" if server_revision and server_revision != revision else "")


def _revision_for(relative: str, revision: str, server_revision: str) -> str:
    return server_revision if relative in SERVER_EXPORT_PATHS and server_revision else revision


def cached_root(runtime: Path, revision: str, server_revision: str = "") -> str:
    if not re.fullmatch(r"[0-9]{1,8}", str(revision or "")):
        return ""
    path = _cache_root(runtime) / _cache_name(str(revision), str(server_revision or ""))
    return str(path) if _valid_tree(path) else ""


def ensure(root: Path, runtime: Path, revision: str, *, package_signature: str = "",
           server_revision: str = "", server_package_signature: str = "",
           force: bool = False) -> dict:
    """建立指定 revision 的只读副本；客户端和 Server 可按各自线上版本导出。"""
    revision = str(revision or "").strip()
    server_revision = str(server_revision or "").strip()
    if not re.fullmatch(r"[0-9]{1,8}", revision) or int(revision) <= 0:
        return {"state": "unavailable", "revision": revision, "reason": "线上版本未解析出有效源码 revision"}
    if server_revision and (not re.fullmatch(r"[0-9]{1,8}", server_revision) or int(server_revision) <= 0):
        server_revision = ""
    root = Path(root).resolve()
    cache_root = _cache_root(runtime)
    cache = cache_root / _cache_name(revision, server_revision)
    combined_signature = "|".join(value for value in (package_signature, server_package_signature) if value)
    with _LOCK:
        marker = _marker(cache)
        if (not force and marker.get("schemaVersion") == CACHE_VERSION and
                marker.get("revision") == revision and
                marker.get("serverRevision", "") == server_revision and
                (not combined_signature or marker.get("packageSignature") in ("", combined_signature)) and
                _valid_tree(cache)):
            if combined_signature and marker.get("packageSignature") != combined_signature:
                marker["packageSignature"] = combined_signature
                try:
                    _write_json(cache / ".revision.json", marker)
                except OSError:
                    pass
            _prune(runtime, cache)
            return {"state": "ready", "revision": revision, "serverRevision": server_revision,
                    "root": str(cache),
                    "sourceRevisionText": marker.get("sourceRevisionText", f"r{revision}"),
                    "packageSignature": marker.get("packageSignature", ""),
                    "cached": True}
        url = _svn_url(root)
        if not url:
            return {"state": "unavailable", "revision": revision, "reason": "源码工作区不是 SVN 工作副本，无法导出指定 revision"}
        temporary = cache.with_name(cache.name + ".new")
        try:
            if temporary.exists():
                shutil.rmtree(temporary, ignore_errors=True)
            temporary.mkdir(parents=True, exist_ok=True)
            for index, relative in enumerate(EXPORT_PATHS):
                # SVN 在 Windows 控制台对中文目标路径会按 ANSI 处理；先导出到 ASCII
                # 临时目录，再由 Python 移动到真正的中文目录名，避免“返回 0 但文件不在”。
                destination = temporary / f".export-{index}"
                target = temporary / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                selected_revision = _revision_for(relative, revision, server_revision)
                completed = _run(["svn", "export", "--force", "--ignore-externals",
                                  "-r", selected_revision, _repo_url(url, relative), str(destination)], root, 180)
                if completed.returncode != 0 or not destination.exists():
                    detail = (completed.stderr or completed.stdout or "").strip()[:600]
                    shutil.rmtree(temporary, ignore_errors=True)
                    return {"state": "unavailable", "revision": revision,
                            "reason": f"SVN 导出 {relative}@{selected_revision} 失败：{detail or '无输出'} "
                                      f"(rc={completed.returncode}, exists={destination.exists()})"}
                if target.exists():
                    shutil.rmtree(target, ignore_errors=True) if target.is_dir() else target.unlink()
                try:
                    shutil.move(str(destination), str(target))
                except OSError as error:
                    shutil.rmtree(temporary, ignore_errors=True)
                    return {"state": "unavailable", "revision": revision,
                            "reason": f"SVN 导出 {relative} 落地失败：{type(error).__name__}"}
            if not _valid_tree(temporary):
                shutil.rmtree(temporary, ignore_errors=True)
                return {"state": "unavailable", "revision": revision, "reason": "导出副本缺少必要的源码目录"}
            marker = {
                "schemaVersion": CACHE_VERSION,
                "revision": revision,
                "serverRevision": server_revision,
                "sourceRevisionText": f"r{revision}" + (
                    f" / Server r{server_revision}" if server_revision and server_revision != revision else ""),
                "packageSignature": combined_signature,
                "exportedAt": datetime.now(timezone.utc).isoformat(),
                "paths": list(EXPORT_PATHS),
            }
            _write_json(temporary / ".revision.json", marker)
            if cache.exists():
                shutil.rmtree(cache, ignore_errors=True)
            temporary.replace(cache)
            _prune(runtime, cache)
            return {"state": "ready", "revision": revision, "serverRevision": server_revision,
                    "root": str(cache),
                    "sourceRevisionText": marker["sourceRevisionText"],
                    "packageSignature": combined_signature, "cached": False}
        except (OSError, subprocess.SubprocessError) as error:
            shutil.rmtree(temporary, ignore_errors=True)
            return {"state": "unavailable", "revision": revision,
                    "reason": f"源码回退副本准备失败：{type(error).__name__}"}


def _source_for(question: dict, runtime: Path) -> dict:
    verification = question.get("verification") or {}
    release = verification.get("onlineRelease") or {}
    windows = release.get("windows") or {}
    server = release.get("server") or {}
    revision = str(verification.get("sourceRevision") or windows.get("sourceRevision") or "")
    server_revision = str(verification.get("serverSourceRevision") or server.get("sourceRevision") or "")
    signature = str(windows.get("packageSignature") or verification.get("onlinePackageSignature") or "")
    server_signature = str(server.get("packageSignature") or "")
    return {"revision": revision, "serverRevision": server_revision, "signature": signature,
            "serverSignature": server_signature, "windows": windows}


def _project_root(question: dict, runtime: Path) -> Path:
    configured = str(question.get("projectRoot") or "")
    if configured:
        return Path(configured)
    try:
        configured = str(_read_json(Path(runtime) / "project-settings.json").get("root") or "")
    except (OSError, ValueError, TypeError):
        configured = ""
    return Path(configured or "D:/QiJiMU")


def run_check(question: dict, runtime: Path, check: str) -> dict | None:
    """运行能对应到线上源码版本的专项；没有匹配专项时返回 None。"""
    project = str(CHECK_PROJECTS.get(check) or "")
    if not project:
        return None
    source = _source_for(question, runtime)
    revision = source["revision"]
    if not revision:
        return {"check": check, "state": "version-unavailable", "coverage": "线上源码版本未解析",
                "basis": "未运行：无法从线上发布槽确定源码 revision", "playerRelease": ""}
    prepared = ensure(_project_root(question, runtime), runtime, revision,
                      package_signature=source["signature"],
                      server_revision=source["serverRevision"],
                      server_package_signature=source["serverSignature"])
    if prepared.get("state") != "ready":
        return {"check": check, "state": "unavailable", "coverage": "线上源码回退副本",
                "basis": prepared.get("reason", "源码副本未准备"), "sourceRevision": revision}
    source_root = Path(prepared["root"])
    project_path = source_root / project
    if not project_path.is_file():
        return {"check": check, "state": "unavailable", "coverage": "线上源码回退副本",
                "basis": "该版本不含对应专项工程", "sourceRevision": revision}
    dotnet = _dotnet_executable(_project_root(question, runtime)) or _dotnet_executable(source_root)
    if not dotnet:
        return {"check": check, "state": "unavailable", "coverage": "线上源码回退副本",
                "basis": "本机没有可用 dotnet SDK，无法运行该版本专项", "sourceRevision": revision}
    fixture = source_root / ".revision-test" / check
    fixture.mkdir(parents=True, exist_ok=True)
    command = [dotnet, "run", "--project", str(project_path), "-c", "Release", "--",
               str(source_root), str(fixture), "--isolated"]
    started = datetime.now(timezone.utc)
    try:
        completed = _run(command, source_root, 300)
    except (OSError, subprocess.SubprocessError) as error:
        return {"check": check, "state": "unavailable", "coverage": "线上源码回退副本",
                "basis": f"专项启动失败：{type(error).__name__}", "sourceRevision": revision}
    output = (completed.stdout or "") + "\n" + (completed.stderr or "")
    tail = output.strip().splitlines()[-80:]
    state = "Succeeded" if completed.returncode == 0 else "Failed"
    receipt = {
        "check": check,
        "state": state,
        "coverage": (f"线上源码 Client r{revision}" +
                     (f" / Server r{source['serverRevision']}" if source["serverRevision"] else "") +
                     f" 独立导出副本；{check} 专项"),
        "basis": "已在该版本源码副本执行专项并读取退出码与输出；不是线上进程实测",
        "sourceRevision": revision,
        "sourceRevisionText": prepared.get("sourceRevisionText", f"r{revision}"),
        "sourceRoot": str(source_root),
        "playerRelease": question.get("playerRelease", ""),
        "exitCode": completed.returncode,
        "startedAt": started.isoformat(),
        "finishedAt": datetime.now(timezone.utc).isoformat(),
        "outputTail": tail,
        "receiptPath": str(_cache_root(runtime) / "receipts" / (uuid4().hex + ".json")),
    }
    _write_json(Path(receipt["receiptPath"]), receipt)
    return receipt


def prepare_for_question(question: dict, runtime: Path) -> dict:
    """仅在有匹配专项时提前回退源码；普通问答不导出整棵树。"""
    check = str(question.get("automaticCheck") or "")
    if not check:
        return {}
    result = run_check(question, runtime, check)
    return result or {}


def public_release(root: Path, runtime: Path) -> dict:
    try:
        return public_view(load_or_inspect(root, runtime))
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
