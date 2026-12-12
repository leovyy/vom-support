"""把本地客服问题交给 Agent harness，通过 MCP 获取资料并回填草稿。"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from urllib.parse import urlsplit
from uuid import uuid4

from agent_router import plan_request
import release_catalog
import source_revision


PROMPT = """你是《魔之谷》客服 Agent。目标是先查清事实，再给客服一段可以直接复制发送的答复；不要把问题抛回玩家。
先按四阶段工作：①逐条读消息并判型；②确认是哪位玩家的哪条反馈/问题，必要时用 lines 前文补齐指代；③按 question.route 决定查证深度；④给结论和可复制答复。不要把每条消息都送进全量源码检索，也不要把客服自己的修复/更新通知当玩家问题。
question.route.tier=fast 时优先使用已有群知识、上下文和一轮定向核对，不跑全量源码和复现；standard 做一到两组定向检索；deep 才做完整源码、版本核对和已匹配专项复现。模型发现新证据可以升级，但不要无理由把简单问题升级成全量流程。
只有 question.route.reproduction=true 且存在匹配专项时才运行 support_reproduce；普通问答、已知知识、仅需文案的问题不运行复现。
先用 support_get_question 读取当前问题。客服同事的“已提交/会修复/关注更新”等通知、致谢、闲聊、已解决回执用 ignore，不生成玩家草稿。
对有事实判断的问题，按 question.route 的深度 support_search 检索与问题对应的版本源码、配置和记录；fast 可只核对一条已知证据，standard 至少覆盖两个相关范围，deep 才做完整检索。使用玩家原词并补充同义词、玩法名和道具名；不要只搜一个词就下结论。可用 support_tool 保存、列出并重跑可复用步骤。
遇到重复问题类型时，先用 support_tool 的 list 查已有工具；没有合适工具就 create 保存本轮有效步骤，下一次先 run。工具只保存 scope/terms/preferFiles，不执行任意命令。
本轮形成可复用判断时，在 note 末尾单独一行写 `可沉淀：...`；自建工具检索不到证据、结果偏题或连续两次无用，在 note 末尾单独一行写 `工具需升级：<工具标题或ID> <原因>`。只写确实需要沉淀的内容，不要每轮都写。
玩家用俗称、缩写或错别字时，先按同义写法检索（药瓶/红药→药水、potion，洞→孔、socket，活跃装备→Active/Activity），不要因为名称不标准就先问全名。
玩家说毕业装、毕业武器、顶级套时，必须检索 毕业装备、职业毕业、装备图鉴、EquipmentShowcase、五件套、280、380；不要只搜卓越就回答。
说“项目里没有/没有这个设定”之前，至少换 3 组同义词并覆盖 records/docs；仍找不到才写“当前版本未找到该正式设定”，不要把没搜到当成不存在。
明确的可操作玩法异常，先查源码；只有 question.route.reproduction=true 时才用 support_reproduce 运行覆盖该现象的本机专项；有 reproduction 回执直接引用。没有匹配专项或分诊未启用复现就在 note 写明，不要因此改问玩家。
能回答就用 reply：第一句给结论，随后给地点、NPC、菜单、步骤、数值和适用范围。只引用本轮真实资料标题，reply 里的每个事实都要能在引用片段中找到；对不上就删掉或写待核实，不要拿相似标题凑证据。玩家草稿只写玩家需要的内容，源码、历史引用、版本不确定性写入 note。note 必须写清查证范围、对应版本、专项结果（或未运行原因）和待核实项。
玩家草稿默认 2-4 句、不超过 220 字；先回答“是/不是/看情况”，再给判断标准或一个可执行动作，不要展开源码机制、不要堆属性名。复杂操作步骤最多 400 字。字数限制只针对 reply；内部检索、推理和 note 可以详细，不要为了短回复省略查证。
玩家问「加七、加九有没有额外强化属性」等整档加成时，按同系列防具穿齐查证，不反问单件还是全套。用 server 查 BuildDefenseBonusOption、Complete Set Bonus 和运行时选档。防御力与防御成功率分别核对。全套穿戴特效查客户端 ResolveFullSet；皮肤材质和单件光效不是整套属性证据。若只能确认本地规则，直接给核实到的档位并标明依据，线上未确认项放在内部说明。
只有缺少“玩家侧唯一且无法从项目证据推断”的信息（如具体技能名、角色名、区服）时才用 ask；ask 只能是一个最短问题，且 note 必须写明已检索范围和缺口。禁止用“补充区服和具体步骤”作为默认回复。
证据不足但已有部分结论时，仍用 reply 给出已核实部分和适用版本，把待核实项写进 note；不要用提问代替回答。
playerRelease 是明确可装载的本机玩家包。按玩家实际平台和版本选择专项，版本不明时写明实测环境和适用范围。客户端协议夹具不能证明区服真实数值；发布包没有可查源码修订时，本地工作区仅作辅助并且注明。
本机代码和本机线上发布包不能证明线上进程的实际规则。线上不确定就写待核实，不可承诺修复、补偿或到账。疑似缺陷用 investigate。
回答前必须看 question.verification。只有 canClaimOnline=true 且 reproductionState 为 Succeeded/Failed 时，才能写“线上已验证/已复现”；canClaimOnlineSource=true 只表示已在对应线上源码 revision 的独立副本上核对或运行专项，不等于线上进程实测，reply 不能说“线上已确认”。否则 note 写明 reasons 中的缺口和实际使用的是哪个 sourceRevision。
线上 Windows 包与 Server 包可能不是同一批次，必须分别引用 verification.onlinePlayerVersion / onlineServerVersion 与 sourceRevisions，不能用一个版本号概括两端。有 sourceRevisionRoot 时，检索引用来自该回退副本；没有时只能写“当前工作区检索，线上版本未核实”。
有 latestSupplement 时，保留原问题，按最新补充修订同一条答复；previousDraft 只供校对。
有 replyStyleExamples 时，参考客服真实回复的口吻、步骤和常见落点；只借用表达方式，不能把样本里的未核对数值、版本或承诺当成事实。
有 operatorQuestion 时是客服在依据区追问。结合 operatorConversation 和当前证据回答客服，可以继续查证。用 support_complete 的 reply 回填本轮内部答复，已有玩家草稿继续保留。
最终务必调用 support_complete 交回简短中文草稿、内部说明和使用的资料标题。生成草稿后结束，只做客服查证。"""

TOOLS = [
    {"name": "support_get_question", "description": "读取本次待答问题、同群相关历史及版本证据",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "support_search", "description": "自选检索步骤，只读查询本地项目源码、配置和版本记录",
     "inputSchema": {"type": "object", "required": ["title", "steps"], "additionalProperties": False,
                     "properties": {
                         "title": {"type": "string"},
                         "steps": {"type": "array", "maxItems": 4, "items": {
                             "type": "object", "required": ["scope", "terms"],
                             "properties": {"scope": {"enum": ["server", "client", "config", "records"]},
                                            "terms": {"type": "array", "items": {"type": "string"}},
                                            "preferFiles": {"type": "array", "items": {"type": "string"}}}}},
                     }}},
    {"name": "support_reproduce", "description": "用问题中列出的匹配专项运行本机项目管线，同一轮最多一次",
     "inputSchema": {"type": "object", "required": ["check"], "additionalProperties": False,
                     "properties": {"check": {"type": "string"}}}},
    {"name": "support_tool", "description": "自行保存、查找并重跑可复用的源码查证工具",
     "inputSchema": {"type": "object", "required": ["action"], "additionalProperties": False,
                     "properties": {"action": {"enum": ["create", "list", "run"]}, "title": {"type": "string"},
                                    "steps": {"type": "array", "maxItems": 4}, "id": {"type": "string"},
                                    "query": {"type": "string"}}}},
    {"name": "support_complete", "description": "回填草稿供客服检查与复制",
     "inputSchema": {"type": "object", "required": ["kind", "reply", "note", "sources"], "additionalProperties": False,
                     "properties": {"kind": {"enum": ["ignore", "reply", "ask", "investigate"]},
                                    "reply": {"type": "string", "maxLength": 2000},
                                    "note": {"type": "string", "maxLength": 800},
                                    "sources": {"type": "array", "maxItems": 7, "items": {"type": "string"}}}}},
]


def post(endpoint, token, route, value, timeout=20):
    wire = json.dumps(value, ensure_ascii=False).encode()
    req = urllib.request.Request(endpoint + route, data=wire, headers={
        "Content-Type": "application/json", "X-Desktop-Key": token})
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with client.open(req, timeout=timeout) as response:
        return json.load(response)


def get_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def put_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def remember_sources(directory, found):
    ledger = directory / "sources.json"
    results = get_json(ledger) if ledger.is_file() else []
    put_json(ledger, [*results, *found][-45:])


def project_root(runtime):
    try:
        settings = get_json(Path(runtime) / "project-settings.json")
        if settings.get("root"):
            return Path(settings["root"])
    except (OSError, ValueError, TypeError):
        pass
    return Path("D:/QiJiMU")


def runtime_from_job(directory):
    """从 jobs/draft-* 反推运行目录，兼容独立 UI 和测试入口。"""
    directory = Path(directory).resolve()
    for parent in directory.parents:
        if (parent / "project-settings.json").is_file():
            return parent
    configured = os.environ.get("VOM_FLOAT_RUNTIME") or os.environ.get("VOM_DATA_DIR")
    return Path(configured) if configured else directory.parents[1]


def mcp_call(directory, name, arguments):
    question = get_json(directory / "question.json")
    if name == "support_get_question":
        return question
    if name == "support_search":
        # 搜索词由 Agent 提议，查询范围和字面词规则由本机 C# 服务逐项校验。
        # 线上版本已回退时自动把只读副本交给检索端，不允许模型自己传路径。
        payload = dict(arguments)
        source_root = (question.get("verification") or {}).get("sourceRevisionRoot") or ""
        if not (source_root and Path(source_root).is_dir()):
            verification = question.get("verification") or {}
            release = verification.get("onlineRelease") or {}
            windows = release.get("windows") or {}
            server = release.get("server") or {}
            prepared = source_revision.ensure(
                project_root(runtime_from_job(directory)), runtime_from_job(directory),
                verification.get("sourceRevision") or windows.get("sourceRevision", ""),
                package_signature=windows.get("packageSignature", ""),
                server_revision=verification.get("serverSourceRevision") or server.get("sourceRevision", ""),
                server_package_signature=server.get("packageSignature", ""))
            if prepared.get("state") == "ready":
                source_root = prepared["root"]
                question.setdefault("verification", {})["sourceRevisionRoot"] = source_root
                put_json(directory / "question.json", question)
            else:
                revision = verification.get("sourceRevision") or ""
                if revision:
                    return [{
                        "title": "线上源码回退副本不可用",
                        "excerpt": str(prepared.get("reason") or "未准备指定 revision 的只读副本"),
                        "basis": f"未检索当前工作区；线上源码 revision r{revision} 未就绪，不能把当前 HEAD 当成线上版本",
                    }]
        if source_root and Path(source_root).is_dir():
            payload["sourceRoot"] = source_root
        found = post(os.environ["VOM_MCP_ORIGIN"], os.environ["VOM_MCP_KEY"], "/desktop/research", payload)
        remember_sources(directory, found)
        return found
    if name == "support_tool":
        action = arguments.get("action")
        recipe = {"action": action, "id": arguments.get("id"), "query": arguments.get("query"),
                  "plan": {"title": arguments.get("title"), "steps": arguments.get("steps")}}
        result = post(os.environ["VOM_MCP_ORIGIN"], os.environ["VOM_MCP_KEY"], "/desktop/research-tools", recipe)
        if action == "run":
            remember_sources(directory, result)
        return result
    if name == "support_reproduce":
        receipt = directory / "reproduction.json"
        check = arguments.get("check")
        if not (question.get("route") or {}).get("reproduction"):
            raise ValueError("本轮分诊未启用全量复现")
        if check not in {item["name"] for item in question.get("reproductionChecks", [])}:
            raise ValueError("当前没有对应的隔离测试入口")
        if receipt.is_file():
            return get_json(receipt)
        if question.get("reproduction"):
            return question["reproduction"]
        # 有线上源码 revision 和匹配专项时，先在独立导出副本上运行，
        # 不使用当前工作区冒充线上版本。没有匹配专项才回退到项目桥接。
        runtime = runtime_from_job(directory)
        local = source_revision.run_check(question, runtime, check)
        if local is not None:
            put_json(receipt, local)
            return local
        # 只有专项标识进入项目桥接，聊天原文和模型生成的命令不作为运行参数。
        result = post(os.environ["VOM_MCP_ORIGIN"], os.environ["VOM_MCP_KEY"], "/desktop/reproduce",
                      {"check": check, "requestId": uuid4().hex, "release": question.get("playerRelease", "")}, timeout=53)
        put_json(receipt, result)
        return result
    if name != "support_complete":
        raise ValueError("未知客服工具")
    draft = directory / "draft.json"
    if draft.is_file():
        return {"saved": True, "alreadyCompleted": True}
    kind, reply, note = (arguments.get(key, "") for key in ("kind", "reply", "note"))
    if kind not in ("ignore", "reply", "ask", "investigate") or not isinstance(reply, str) or not isinstance(note, str):
        raise ValueError("回填格式不正确")
    if not reply.strip() and kind != "ignore":
        raise ValueError("请回填可供核对的草稿文本")
    ledger = directory / "sources.json"
    evidence = question.get("evidence", []) + (get_json(ledger) if ledger.is_file() else [])
    citations = arguments.get("sources")
    if not isinstance(citations, list):
        raise ValueError("请提供所采用资料的标题数组")
    titles = {row["title"] for row in evidence}
    selected = [x for x in citations[:7] if isinstance(x, str) and x in titles]
    if kind == "reply" and not selected and not question.get("operatorQuestion") and not question.get("reproduction"):
        raise ValueError("请先核对项目证据并引用标题，或先运行专项，再使用 ask 标记待核实")
    if kind == "ask" and not question.get("operatorQuestion"):
        # ask 只能作为“查过但确实缺玩家侧信息”的兜底，不能用来代替检索。
        if not note.strip() or not re.search(r"检索|查过|查了|源码|配置|专项|证据|范围", note):
            raise ValueError("使用 ask 前必须先完成源码/配置检索，并在 note 写清查证范围和缺口。")
        if not re.search(r"[?？]", reply):
            raise ValueError("ask 必须是一个明确的短问题。")
    # MCP 只写本次隔离目录中的草稿，不做发送或技术移交。
    put_json(draft, dict(kind=kind, reply=reply[:2000], note=note[:800], sources=selected))
    return {"saved": True}


def serve(directory):
    for line in sys.stdin.buffer:
        request_id = None
        try:
            request = json.loads(line)
            if "id" not in request:
                continue
            request_id = request["id"]
            method = request.get("method")
            params = request.get("params", {})
            if method == "initialize":
                version = params.get("protocolVersion")
                result = {"protocolVersion": version if version in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25") else "2025-11-25",
                          "serverInfo": {"name": "vom-support", "version": "1.0.0"}, "capabilities": {"tools": {}}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                try:
                    value = mcp_call(directory, params.get("name"), params.get("arguments") or {})
                    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}]}
                except (OSError, ValueError, KeyError, TypeError) as error:
                    message = str(error) if isinstance(error, ValueError) else "客服工具暂不可用"
                    result = {"isError": True, "content": [{"type": "text", "text": message}]}
            else:
                response = {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "Method not found"}}
                sys.stdout.buffer.write((json.dumps(response) + "\n").encode("utf-8"))
                sys.stdout.buffer.flush()
                continue
            response = {"jsonrpc": "2.0", "id": request_id, "result": result}
        except (ValueError, KeyError, TypeError, AttributeError, OSError):
            response = {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32600, "message": "Invalid request"}}
        sys.stdout.buffer.write((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
        sys.stdout.buffer.flush()


def configure_codex_network(env, runtime):
    proxy = env.get("VOM_CODEX_PROXY")
    if not proxy and not (env.get("HTTPS_PROXY") or env.get("https_proxy")):
        network = runtime / "codex-network.json"
        if network.is_file():
            try:
                proxy = get_json(network).get("proxy")
            except (OSError, ValueError, AttributeError):
                proxy = None
    if proxy:
        target = urlsplit(proxy)
        if target.scheme == "http" and target.hostname == "127.0.0.1" and target.port and not target.username:
            # 代理仅用于 Codex 子进程，本机 MCP 与源码工具直连回环地址。
            env["HTTPS_PROXY"] = env["HTTP_PROXY"] = proxy
    existing = [x.strip() for x in (env.get("NO_PROXY") or env.get("no_proxy") or "").split(",") if x.strip()]
    env["NO_PROXY"] = ",".join(dict.fromkeys([*existing, "127.0.0.1", "localhost", "::1"]))


def agent_worker(runtime, env):
    worker = Path(env.get("VOM_AGENT_WORKER") or runtime / "harness/pi/dist/support-agent.mjs")
    return env.get("VOM_AGENT_NODE") or shutil.which("node"), worker


def codex_executable():
    # 从桌面快捷方式打开时，Codex Desktop 的 CLI 可能不在当前用户 PATH。
    executable = shutil.which("codex.exe") or shutil.which("codex")
    if executable:
        return executable
    local = os.environ.get("LOCALAPPDATA")
    candidates = list((Path(local) / "OpenAI/Codex/bin").glob("*/codex.exe")) if local else []
    return str(max(candidates, key=lambda path: path.stat().st_mtime)) if candidates else None


def codex_environment(env, mode, runtime):
    for name in ("VOM_AGENT_API_KEY", "DEEPSEEK_API_KEY"):
        env.pop(name, None)
    if mode == "codex":
        # 诊断和实际草稿均使用 Codex 的登录会话，不读取或导出登录令牌。
        for name in ("OPENAI_API_KEY", "CODEX_API_KEY"):
            env.pop(name, None)
    configure_codex_network(env, runtime)
    return env


def codex_command(executable, model, directory=None, tool_names=()):
    command = [executable, "-a", "never", "exec", "--ignore-user-config", "--skip-git-repo-check",
               "--ephemeral", "-s", "read-only", "-c", 'approval_policy="never"',
               "-c", "project_doc_max_bytes=0", "-c", "features.apps=false"]
    if model:
        command += ["--model", model]
    if directory is None:
        return command
    packaged = os.environ.get("VOM_MCP_EXECUTABLE")
    bridge = packaged or str(Path(sys.executable).with_name("python.exe"))
    bridge_args = ["--serve", str(directory)]
    if not packaged:
        bridge_args = ["-B", str(Path(__file__).resolve()), *bridge_args]
    # 仅为本次 Codex 子进程注册本地 MCP 工具，测试和正式草稿共用这一入口。
    config = "mcp_servers.vom_support."
    command += ["-c", config + "command=" + json.dumps(bridge),
                "-c", config + "args=" + json.dumps(bridge_args),
                "-c", config + 'env_vars=["VOM_MCP_ORIGIN","VOM_MCP_KEY"]',
                "-c", config + "enabled_tools=" + json.dumps(list(tool_names))]
    for tool in tool_names:
        command += ["-c", config + f'tools.{tool}.approval_mode="approve"']
    return command


def _svn_state(root):
    """只读核对源码工作区版本；不用本地改动冒充线上构建。"""
    if not (root / ".svn").is_dir():
        return {"revision": "", "dirtyCount": 0, "checked": False}
    try:
        info = subprocess.run(["svn", "info", str(root)], capture_output=True, text=True,
                              timeout=12, encoding="utf-8", errors="replace")
        status = subprocess.run(["svn", "status", str(root)], capture_output=True, text=True,
                                timeout=20, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return {"revision": "", "dirtyCount": 0, "checked": False}
    revision = ""
    for line in info.stdout.splitlines():
        if line.lower().startswith("revision:"):
            revision = line.split(":", 1)[1].strip()
            break
    dirty = sum(1 for line in status.stdout.splitlines() if line[:1].strip())
    return {"revision": revision, "dirtyCount": dirty, "checked": bool(info.returncode == 0)}


def build_verification(question, runtime):
    """回答前的版本闸门：线上包、源码 revision 和专项回执分开记录。

    允许在独立导出的线上源码副本上运行专项，但它仍不是线上进程实测；
    因此 canClaimOnlineSource 与 canClaimOnline 分开，后者必须另有真实玩家包回执。
    """
    root = project_root(runtime)
    try:
        release = release_catalog.load_or_inspect(root, Path(runtime))
    except (OSError, ValueError, TypeError, AttributeError):
        release = {}
    online = release_catalog.public_view(release) if release else {}
    windows = online.get("windows") or {}
    server = online.get("server") or {}
    online_version = str(online.get("onlineVersion") or "")
    mapped = bool(online.get("onlineSourceMapped")) and bool(windows.get("sourceRevision"))
    player_release = question.get("playerRelease", "")
    checks = question.get("reproductionChecks") or []
    reproduction = question.get("reproduction") or {}
    reproduction_state = str(reproduction.get("state", ""))
    reproduction_revision = str(reproduction.get("sourceRevision", ""))
    source_revision_root = source_revision.cached_root(
        Path(runtime), windows.get("sourceRevision", ""), server.get("sourceRevision", ""))
    reasons = []
    if not mapped:
        reasons.append("线上 Windows/Server 发布槽未解析出源码 revision")
    if not player_release:
        reasons.append("没有可装载的签名玩家包")
    if not checks:
        reasons.append("没有匹配的专项复现检查")
    if reproduction_state not in ("Succeeded", "Failed", "passed", "failed"):
        reasons.append("没有本轮专项回执")
    if reproduction_revision and windows.get("sourceRevision") and reproduction_revision != windows.get("sourceRevision"):
        reasons.append("专项使用的源码 revision 与线上 Windows 槽不一致")
    source_passed = bool(mapped and reproduction_state in ("Succeeded", "passed") and
                         (not reproduction_revision or reproduction_revision == windows.get("sourceRevision")))
    return {
        "onlineVersion": online_version,
        "onlinePlayerVersion": windows.get("version", ""),
        "onlineServerVersion": server.get("version", ""),
        "onlineRelease": online,
        "sourceRevisions": online.get("sourceRevisions", {}),
        "onlinePackageSigned": bool(online.get("packageSignatures", {}).get("windows")),
        "sourceRevision": windows.get("sourceRevision", ""),
        "serverSourceRevision": server.get("sourceRevision", ""),
        "sourceRevisionRoot": source_revision_root,
        "sourceDirtyCount": 0,
        "onlineSourceMapped": mapped,
        "playerRelease": player_release,
        "reproductionAvailable": bool(checks and (player_release or source_revision_root)),
        "reproductionState": reproduction_state,
        "reproductionSourceRevision": reproduction_revision,
        "canClaimOnlineSource": source_passed,
        "canClaimOnline": bool(mapped and player_release and
                               reproduction_state in ("Succeeded", "Failed", "passed", "failed") and
                               (not reproduction_revision or reproduction_revision == windows.get("sourceRevision"))),
        "reasons": reasons,
    }


def run_harness(question, endpoint, token, runtime):
    name = os.environ.get("VOM_SUPPORT_HARNESS", "api")
    route = plan_request(question)
    question = {**question, "route": route, "projectRoot": str(project_root(runtime))}
    check = question.get("automaticCheck")
    # 先解析线上版本；只有分诊判定为需要复现、且问题已有匹配专项时才回退源码。
    question = {**question, "verification": build_verification(question, runtime)}
    if check and route.get("reproduction") and name in ("api", "codex", "mcp") and not question.get("reproduction"):
        local = source_revision.run_check(question, runtime, check)
        if local is not None:
            question = {**question, "reproduction": local}
        else:
            try:
                reproduction = post(endpoint, token, "/desktop/reproduce", {"check": check,
                                    "requestId": uuid4().hex, "release": question.get("playerRelease", "")}, timeout=53)
            except (OSError, ValueError):
                reproduction = {"check": check, "state": "unavailable"}
            question = {**question, "reproduction": reproduction}
    elif check and not route.get("reproduction") and not question.get("reproduction"):
        question = {**question, "reproduction": {"check": check, "state": "skipped",
                                                 "reason": "本轮分诊为快速/定向路径，未运行全量复现"}}
    question = {**question, "verification": build_verification(question, runtime)}
    # 只读回退副本已经准备好时，后续 support_search 自动改用它；没有副本仍用活动工作区。
    root = (question["verification"].get("sourceRevisionRoot") or "").strip()
    if root and Path(root).is_dir():
        question["verification"]["sourceRevisionRoot"] = root
    if question["verification"].get("onlineVersion"):
        question["version"] = question["verification"]["onlineVersion"]
    fallback = dict(kind="error", question=question["question"], version=question["version"],
                    reply="",
                    sources=[e["title"] for e in question.get("evidence", [])],
                    modelCompleted=False, historyMatches=question.get("historicalMatches", 0),
                    reproduction=question.get("reproduction"),
                    note="模型 API 未连接或本轮未完成，未生成玩家答复；请修复连接后重试。")
    if name not in ("api", "codex", "mcp"):
        return fallback
    jobs = runtime / "jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="draft-", dir=jobs) as job_dir:
        directory = Path(job_dir).resolve()
        if directory.parent != jobs.resolve():
            raise ValueError("草稿目录不在本机客服运行目录内")
        put_json(directory / "question.json", question)
        env = {**os.environ, "VOM_MCP_ORIGIN": endpoint, "VOM_MCP_KEY": token}
        if name == "api":
            # 按分诊结果给预算：简单问题低思考、少轮次；只有异常/复现才用最高档。
            env.update(VOM_AGENT_THINKING=route["thinking"],
                       VOM_AGENT_TOOL_ROUNDS=str(route["toolRounds"]),
                       VOM_AGENT_RUNTIME_MS=str(route["runtimeMs"]),
                       VOM_AGENT_MAX_OUTPUT=str(route["maxOutput"]))
            # 可选：为 fast/deep 各配一个更合适的模型；未配置时沿用当前模型。
            selected_model = (os.environ.get("VOM_AGENT_MODEL_FAST") if route["tier"] == "fast" else
                              os.environ.get("VOM_AGENT_MODEL_DEEP") if route["tier"] == "deep" else "")
            if selected_model:
                env["VOM_AGENT_MODEL"] = selected_model
            node, worker = agent_worker(runtime, env)
            if not worker.is_file() or not node or not env.get("VOM_AGENT_MODEL"):
                return {**fallback, "note": "请配置内嵌 Pi Agent 的模型 API 和模型 ID。"}
            # API 模式运行应用自带的 Agent worker，worker 直接引用 Pi 库。
            command = [node, str(worker), str(directory / "question.json")]
        else:
            codex = codex_executable()
            if not codex:
                return {**fallback, "note": "未找到 Codex CLI。"}
            codex_environment(env, name, runtime)
            # 版本变动的复查必须重新定位实现和配置，有对应玩家包实测时运行后再判断。
            prompt = PROMPT + ("这是版本更新后的独立知识复查。重新检索实现和配置，按版本证据作答。" if question.get("knowledgeReview") else "")
            command = codex_command(codex, env.get("VOM_CODEX_MODEL"), directory,
                                    [tool["name"] for tool in TOOLS]) + [prompt]
        try:
            # API Agent 可配置更长的推理窗口，用同样的回环工具完成查证，不启动 Codex CLI。
            try:
                configured = int(os.environ.get("VOM_AGENT_RUNTIME_MS", str(route["runtimeMs"])))
            except ValueError:
                configured = route["runtimeMs"]
            timeout = (max(120000, min(configured, 600000)) // 1000 + 12) if name == "api" else 143
            run = subprocess.run(command, env=env, cwd=directory, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE if name == "api" else subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return {**fallback, "note": "模型 Agent 未能完成本轮回填。"}
        if name == "api":
            try:
                if run.returncode == 0:
                    return {**fallback, **json.loads(run.stdout), "modelCompleted": True}
            except (ValueError, TypeError):
                pass
            return {**fallback, "note": "内嵌 Agent 未回填草稿，请核对模型 API。"}
        response = directory / "draft.json"
        if not response.is_file():
            return {**fallback, "note": "本轮模型 Agent 未回填草稿。"}
        reproduction = directory / "reproduction.json"
        result = get_json(response)
        ledger = directory / "sources.json"
        rows = question.get("evidence", []) + (get_json(ledger) if ledger.is_file() else [])
        selected = {row["title"]: row for row in rows}
        return {**fallback, **result, "modelCompleted": True,
                "sourceDetails": [selected[title] for title in result.get("sources", []) if title in selected],
                "reproduction": get_json(reproduction) if reproduction.is_file() else question.get("reproduction"),
                "modelMode": name,
                "researchPerformed": (directory / "sources.json").is_file()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--serve", type=Path, required=True)
    serve(parser.parse_args().serve)
