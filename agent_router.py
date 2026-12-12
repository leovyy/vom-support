"""按问题复杂度分配模型思考、工具轮次和检索深度。

这里只做轻量的本地分诊，不替代模型判断。分诊结果会写进 question.route，
Agent 仍可在发现新证据时升级；但不会把简单问答默认送进全量源码检索和复现。
"""

from __future__ import annotations

import re


DEEP_SIGNAL = re.compile(
    r"报错|错误|异常|闪退|黑屏|卡死|卡住|掉线|掉帧|无法|进不去|登不上|打不开|"
    r"不能|失效|不生效|不对|不一致|没反应|没到账|没收到|不显示|不刷新|吞了|消失|丢失|"
    r"崩溃|失败|复现|修复|bug|外挂|封号|回档|扣除|少了|多了|数值|伤害|防御|加成|"
    r"属性|技能|装备|套装|掉落|概率|经验|爆率|充值|到账", re.I)
SIMPLE_SIGNAL = re.compile(
    r"在哪|哪里|去哪儿|怎么下载|怎么安装|怎么进|怎么玩|怎么领|怎么用|怎么设置|"
    r"是什么|有哪些|有什么|多少|多久|能不能|可以吗|可以玩|能玩|支持吗|支持哪些|"
    r"官网|下载|平台|职业|区服|开服|礼包|活动|更新|公告|区别|条件|要求|"
    r"手机|安卓|苹果|电脑|PC|帧率", re.I)
FOLLOWUP = re.compile(r"这个|那个|上述|刚才|还是|同样|一样|也是|然后|接着|具体|详细|继续")
BUG_CONTEXT = re.compile(r"区服|角色|时间|步骤|截图|报错码|错误码|版本|客户端", re.I)


def message_kind(text: str, *, staff: bool = False, security: str = "") -> str:
    """给单条群消息一个可审计的粗分类，供实时队列和样本学习使用。"""
    body = (text or "").strip()
    if not body:
        return "empty"
    if security in ("scam", "ad"):
        return security
    if staff:
        return "staff-notice" if security == "staff-notice" else "staff"
    if re.search(r"已提交|已反馈|会修复|关注更新|感谢反馈|已处理|正在排查", body):
        return "staff-notice"
    if re.search(r"[?？]|请问|求助|帮忙|麻烦|怎么|如何|为什么|为啥|多少|哪[里个儿]|能不能|有没有|可以吗", body):
        return "question"
    if DEEP_SIGNAL.search(body):
        return "symptom"
    return "chat"


def _question_text(question: dict) -> str:
    text = str(question.get("question") or "").strip()
    if text:
        return text
    lines = question.get("lines") or []
    for row in reversed(lines):
        if isinstance(row, dict) and str(row.get("text") or "").strip():
            return str(row["text"]).strip()
    return ""


def _history_size(question: dict) -> int:
    lines = question.get("lines") or []
    return len(lines) if isinstance(lines, list) else 0


def plan_request(question: dict) -> dict:
    """返回本轮的执行预算。

    fast: 已知/短问答，低思考、少量或零源码检索。
    standard: 需要一到两组定向证据的普通反馈。
    deep: 异常、版本差异、复现、客服追问或证据冲突，才允许全量查证和复现。
    """
    text = _question_text(question)
    history = _history_size(question)
    check = str(question.get("automaticCheck") or "")
    has_repro = bool(question.get("reproductionChecks"))
    reproduced = bool(question.get("reproduction"))
    operator = bool(question.get("operatorQuestion"))
    review = bool(question.get("knowledgeReview"))
    deep = bool(operator or review or check or reproduced or re.search(r"复现|回归|专项|版本差异", text))
    if DEEP_SIGNAL.search(text):
        deep = True
    if len(text) >= 180 or history >= 24:
        deep = True
    if question.get("historicalMatches", 0) and "历史" in str(question.get("note", "")):
        deep = True

    # 明确带异常/复现的短句也不能被“简单问法”降级。
    simple = bool(not deep and SIMPLE_SIGNAL.search(text) and len(text) <= 90 and not BUG_CONTEXT.search(text))
    if FOLLOWUP.search(text) and history >= 4:
        simple = False
    if not deep and not simple:
        tier = "standard"
    else:
        tier = "deep" if deep else "fast"

    if tier == "fast":
        route = {
            "tier": tier, "thinking": "low", "toolRounds": 8,
            "runtimeMs": 150000, "maxOutput": 16384,
            "sourcePolicy": "one", "reproduction": False,
            "reason": "短问答/群知识可答，先走低思考快速路径",
        }
    elif tier == "standard":
        route = {
            "tier": tier, "thinking": "medium", "toolRounds": 18,
            "runtimeMs": 300000, "maxOutput": 32768,
            "sourcePolicy": "targeted", "reproduction": False,
            "reason": "普通反馈，做一到两组定向证据核对",
        }
    else:
        route = {
            "tier": tier, "thinking": "max", "toolRounds": 36,
            "runtimeMs": 600000, "maxOutput": 65536,
            "sourcePolicy": "full", "reproduction": bool(check or reproduced or has_repro),
            "reason": "异常/版本/复现/追问，允许完整查证",
        }
    # 复现只对已匹配的专项开放；没有专项时即使 deep 也不空跑。
    route["reproduction"] = bool(route["reproduction"] and has_repro)
    route["check"] = check if route["reproduction"] else ""
    route["hasReproductionChecks"] = has_repro
    route["contextLines"] = history
    return route
