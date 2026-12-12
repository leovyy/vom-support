"""把落点绑定到微信聊天窗口，并复用现有的只读截图与中文 OCR。"""

from collections import OrderedDict, deque
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import hashlib
from io import BytesIO
import os
from pathlib import Path
import re
import sys
import time
import unicodedata
from uuid import uuid4

from PIL import Image, ImageOps
import numpy as np

from ocr_probe import incoming_regions, make_transport, QUESTION, MENTION
from agent_router import message_kind


MEMBER_COUNT = re.compile(r"[（(]\s*([0-9OSILBZ|\s]{1,9})(?:人)?\s*[）)]", re.I)
SYMPTOM = re.compile(r"报错|闪退|黑屏|卡死|卡住|卡在|掉线|掉帧|无法|进不去|登不上|打不开|点不了|不能用|没到账|没反应|不显示|没收到|不刷新|没刷新|吞了|消失|丢失|异常|失败|(?:倒计时|计时).{0,20}(?:不动|停在|不对)|(?:[a-z]+\d+)?bug", re.I)
REQUEST = re.compile(r"请问|求助|求教|问一下|想问|帮忙(?:看|查)|麻烦(?:看|查)|多少|多久|几(?:级|点|次|个|分钟|秒)|哪(?:个|里|儿|边)|咋(?:办|弄|玩|进)|怎么(?:不|才能|才|弄|办|进|打|用)|为什么|为啥|如何|有啥|什么(?:时候|条件|区别|用)|能(?:加|领|用|开|转)(?:多少|几)|啥(?:时候|意思|条件)")
SUGGESTION = re.compile(r"^(?:目前|现在|还)?(?:建议(?:加|补|改|把)|缺(?:一个|个|少了?))(?=.{3,})")
HANDLED = re.compile(r"^(?:已解决|已到账|搞定了|找到了|没事了|知道了|好了[，,。!！\s]*谢谢)|^(?:不会|没有)(?:闪退|报错|掉线|卡住|黑屏)|^(?:应该|可能|估计|我觉得).{0,18}(?:掉线|卡住|异常|失败)")
SOCIAL = re.compile(r"^(?:哈+|啊+|嗯+|好+[的吧啊]?|哦+|谢(?:谢|啦)|收到|在吗|有人吗|是吗|真的?吗|可以吗|行吗|对吗|懂了|是啊|笑死|[?？!！.。…\s]+|\[[^\]]{1,8}\])(?:[呀啊呢哈?？!！,，.。…\s]|[\U0001f300-\U0001faff])*$")
HAN_GAP = re.compile(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])")
MAIN_TITLES = ("微信", "WeChat", "Weixin")
NUMBERS_FROM_OCR = str.maketrans("OSILBZ|", "0511821")
NEW_TOPIC = re.compile(r"^(?:(?:另外|还有|对了)[，、：:\s]*)?(?:再问|换个问题|另一个问题|另外一个问题|还有个问题|还有一个问题)")
CONTINUES = re.compile(r"^(?:(?:我(?:再)?|另外|再)?补充|忘了说|我(?:指|说)的是|具体是|就是指|我的意思是|刚才(?:那个|说的|的问题)|还是(?:一样|不行|没|进不去|打不开)|重试后|试过了|按你说的)")
DETAIL = re.compile(r"^(?:(?:[0-9一二三四五六七八九十]{1,5}(?:区|服|线)|(?:PC|安卓|iOS|Windows|手机)端?)(?:$|[，。！,\s])|(?:客户端版本|区服|角色等级|报错码|错误码|时间|步骤)[：:])", re.I)
LEADING_MENTION = re.compile(r"^(?:@[^\s，,:：]+[\s，,:：]+)+")
QUOTED = re.compile(r"^(?:[>＞]|转发(?:的聊天记录)?[:：]|群公告[:：])")
# 客服同事的提交/修复/更新通知不是玩家问题，不能因为带“bug”就触发答复卡。
SERVICE_NOTE = re.compile(
    r"^(?:(?:已(?:经)?|刚刚)?(?:提交|反馈|记录|上报|转交)(?:给)?(?:技术|开发|官方|策划|后台)"
    r"|(?:已经?|刚刚)?(?:提交|反馈)(?:了)?(?:bug|问题)"
    r"|(?:会|将)(?:尽快|第一时间|后续)?(?:修复|处理|更新|优化)"
    r"|(?:请|可以|记得)?关注(?:一下)?(?:后续|之后|的)?(?:更新|公告|日志|版本)"
    r"|(?:技术|开发|官方|策划|后台)(?:正在|已经|已)?(?:排查|修复|处理|核实)"
    r"|(?:该|这个|此)?(?:问题|bug|BUG)(?:已|已经)?(?:修复|记录|提交|反馈)"
    r"|感谢(?:你的|您的)?(?:反馈|理解|耐心))")
# 群里有多个客服账号时，按昵称识别同事的发言，避免把同事的答复当成玩家提问。
STAFF_NAME = re.compile(r"客服|小助手|官方|管理|GM|苏糖|WeeeSong|值班|接待", re.I)
# 公安部刑侦局《2026版防范电信网络诈骗宣传手册》的十类高发手法，做成组合特征，避免只凭“充值”误报。
SCAM_GROUPS = (
    ("刷单返利", re.compile(r"刷单|返利|垫付|做任务|佣金|日赚|兼职.{0,8}(?:赚|佣金)|点赞.{0,8}(?:赚|佣金)")),
    ("投资理财", re.compile(r"稳赚|内幕|高额回报|投资导师|带单|荐股|博彩|洗码|彩票")),
    ("冒充客服", re.compile(r"(?:退款|理赔|退换).{0,24}(?:银行卡|验证码|屏幕共享)|(?:客服|物流).{0,24}(?:退款|理赔).{0,24}(?:验证码|银行卡)")),
    ("冒充公检法", re.compile(r"安全账户|公检法|涉嫌.{0,12}(?:洗钱|犯罪)|通缉令")),
    ("贷款征信", re.compile(r"无抵押|免征信|放款快|保证金|解冻费|刷流水")),
    ("游戏交易", re.compile(r"(?:低价|折扣|代充|代练|账号买卖|装备交易|私下交易|平台外).{0,24}(?:转账|付款|押金|保证金|解冻)|(?:先付款|先交.{0,8}(?:押金|保证金)).{0,24}(?:装备|账号|充值)")),
    ("婚恋交友", re.compile(r"(?:网恋|交友|恋人|对象).{0,24}(?:投资|转账|平台)|(?:投资|转账).{0,24}(?:网恋|交友)")),
    ("冒充熟人", re.compile(r"(?:领导|熟人|亲戚|朋友).{0,24}(?:转账|借钱|汇款)|(?:转账|借钱|汇款).{0,24}(?:领导|熟人)")),
    ("机票退改签", re.compile(r"机票.{0,24}(?:退改签|航班取消).{0,24}(?:理赔|转账|验证码)")),
    ("远程控制", re.compile(r"(?:屏幕共享|远程控制|小众.{0,8}(?:软件|APP)|下载.{0,8}APP|点击.{0,8}链接).{0,24}(?:验证码|银行卡|转账|贷款)")),
    ("现金黄金", re.compile(r"(?:现金|黄金|金条).{0,24}(?:寄|指定地点|指定人员|上门取)")),
    ("站外引流", re.compile(r"(?:加|进|扫).{0,6}(?:QQ|微信|VX|vx|群)|私聊|扫码入群|脱离平台")),
)
SCAM_STRONG = re.compile(r"刷单返利|安全账户|公检法|通缉令|洗钱|屏幕共享|远程控制|无抵押|免征信|解冻费|刷流水|内幕消息|稳赚不赔|投资导师|带单")
AD = re.compile(r"(?:出售|回收|收购|代练|代充|折扣|优惠|元宝|金币|装备|账号|交易群|工作室|接单|推广|广告|出[售号装]|收[购号装]).{0,24}(?:价格|便宜|优惠|私聊|加群|联系|元宝|金币|装备|账号|充值)|(?:出|收|卖|买)(?:号|装备|金币|元宝)")
STAFF_NOTICE = re.compile(r"更新|维护|公告|活动|礼包|版本|修复|补偿|上新|广告|推广|充值优惠|维护完成")


def security_signal(text, staff=False):
    """区分玩家广告/诈骗与客服自己的广告、更新通知。"""
    body = LEADING_MENTION.sub("", text).strip()
    if not body:
        return ""
    if staff:
        # 同事发的更新、活动、礼包和推广只作为上下文，不触发玩家广告/诈骗提醒。
        return "staff-notice" if (STAFF_NOTICE.search(body) or AD.search(body)) else ""
    hits = [name for name, pattern in SCAM_GROUPS if pattern.search(body)]
    if len(hits) >= 2 or SCAM_STRONG.search(body):
        return "scam"
    if AD.search(body):
        return "ad"
    return ""
SUSPECT_OCR = re.compile(r"(?:能|可)(?:加|领|用|开|转)少|\ufffd")
NAME_REQUEST = re.compile(r"(?:哪个|什么)(?:技能|道具|增益|效果|buff)|(?:技能|道具|增益|效果|buff).{0,10}(?:名字|名称|叫什么|叫啥|全名)|(?:名字|名称|全名).{0,10}(?:技能|道具|增益|效果|buff)", re.I)
SHORT_NAME = re.compile(r"^[《【“\"]?[\w\u3400-\u9fff·\- ]{2,24}[》】”\"]?[。.!！]?$", re.I)
SHORT_CHAT = re.compile(r"^(?:等一下|我看看|我看一下|不知道|没看清|先试试|不清楚|我试试|没注意|忘了|稍等|已经|不是|可能|应该|大概|我这边|在[哪这那冰地城]|谢|收到)")


def feedback_signal(text):
    # @ 只提供上下文。过滤寒暄、转发、已解决回执及明显的群友推测，再识别具体问法和症状。
    body = LEADING_MENTION.sub("", text).strip(" ，,。！!…")
    if not body or QUOTED.match(body) or SOCIAL.fullmatch(body):
        return ""
    # 客服同事的“已提交/会修复/关注更新”是处理通知，不是玩家反馈；带明确问句时仍按提问处理。
    if SERVICE_NOTE.match(body) and not REQUEST.search(body) and not re.search(r"[?？]", text):
        return ""
    if REQUEST.search(body) or QUESTION.search(body) and len(body.rstrip("?？")) >= 4:
        return "question"
    if SYMPTOM.search(body) and not HANDLED.match(body):
        return "symptom"
    if SUGGESTION.match(body):
        return "suggestion"
    return ""


def ocr_image(crop, verify=False):
    gray = crop.convert("L")
    if np.asarray(gray).mean() < 138:
        gray = ImageOps.invert(gray)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    # 小字号连笔容易丢掉笔画。复读时放大，并把气泡底色推近白色，再交给同一中文 OCR。
    return gray.point(lambda p: min(255, int(p * 1.45))).resize(
        (gray.width * 2, gray.height * 2), Image.Resampling.LANCZOS) if verify else gray


def ocr_variants(primary, verified):
    if not primary or not verified or primary == verified:
        return primary or verified, ""
    # 用能解释的常见问句结构选读法。数字、专名及其他分歧交给客服核对，不靠词表自动补造。
    def value(text):
        return (int(bool(feedback_signal(text))) +
                2 * bool(re.search(r"能加多少|加多少(?:防御|攻击)|多少(?:级|点|防御|攻击)|(?:区服|报错码)[:：]", text)) -
                bool(SUSPECT_OCR.search(text)))

    def comparable(text):
        return "".join(c for c in text if c.isalnum() or c == "@")
    if comparable(primary) == comparable(verified):
        return primary, ""
    if value(verified) > value(primary) and not SUSPECT_OCR.search(primary):
        return verified, primary
    return primary, verified


def recognize_bubbles(crops, recognize_lines, verify=False):
    ready = [(key, ocr_image(crop, verify)) for crop, key in crops]
    results = {}
    # 打包上限避免多条长消息叠起来超过 Windows OCR 的图像尺寸限制。
    while ready:
        batch, height = [], 0
        while ready and (not batch or height + ready[0][1].height + 20 <= 1700):
            key, image = ready.pop(0)
            batch.append((height, key, image))
            height += image.height + 20
        packed = Image.new("L", (max(image.width for _, _, image in batch) + 20, height), 255)
        for y, _, image in batch:
            packed.paste(image, (10, y + 10))
        lines = recognize_lines(packed)
        for y, key, image in batch:
            inside = [(line, box) for line, box in lines if y + 3 <= (box[1] + box[3]) / 2 < y + image.height + 17]
            results[key] = clean("".join(line for line, _ in sorted(inside, key=lambda item: (item[1][1], item[1][0]))))
    return results


def clean(text):
    return HAN_GAP.sub("", unicodedata.normalize("NFKC", text)).strip()


def title_key(text):
    return "".join(clean(text).split())


def member_marker(text):
    for match in MEMBER_COUNT.finditer(text):
        raw = "".join(match[1].upper().split())
        if any(c.isdigit() for c in raw):
            digits = raw.translate(NUMBERS_FROM_OCR)
            if digits.isascii() and digits.isdecimal() and 3 <= int(digits) <= 50000:
                return match
    return None


@dataclass(frozen=True)
class Group:
    hwnd: int
    pid: int
    caption: str
    name: str


class GroupWindowChanged(RuntimeError):
    """原窗口句柄或当前显示的群已改变，可重新确认同一个群。"""


@dataclass(frozen=True)
class Message:
    text: str
    sender: str
    fingerprint: str = ""
    alternate: str = ""
    uncertain: bool = False
    display: str = ""
    evidence: bytes = field(default=b"", repr=False, compare=False)

    @property
    def key(self):
        return self.sender, self.fingerprint or "".join(self.text.split())

    @property
    def outgoing(self):
        return self.sender == "desktop-account"

    def data(self):
        return {"text": self.text[:700], "sender": self.sender,
                **({"ocrAlternate": self.alternate[:700]} if self.alternate else {}),
                **({"ocrUncertain": True} if self.uncertain else {})}


@dataclass
class FeedbackCase:
    original: Message
    touched: float
    id: str = field(default_factory=lambda: uuid4().hex[:12])
    revision: int = 1
    supplements: deque = field(default_factory=lambda: deque(maxlen=4))
    draft_recorded: bool = False
    waiting_for: str = ""
    asked_at: float = 0.0
    joined: dict = field(default_factory=dict)

    def people(self):
        names = [self.original.display or next((r.display for r in self.supplements if r.display), "") or "昵称待核对"]
        return list(dict.fromkeys((*names, *self.joined.values())))

    def expect_detail(self, draft, now=None):
        # 生成补问即开始等待，是否从微信发送不能靠剪贴板推断。
        self.waiting_for = "effect-name" if NAME_REQUEST.search(draft) else ""
        self.asked_at = time.monotonic() if now is None else now

    def matches_requested_detail(self, text, now):
        if self.waiting_for != "effect-name" or now - self.asked_at > 1200:
            return False
        # 仅同一玩家可以用不带问号的名称答复补问。时间、数量、回执和疑似闲聊不填进名称槽。
        value = re.sub(r"^(?:(?:就是|叫|是)\s*|(?:buff|技能|道具|效果)(?:名(?:称)?|名字)?\s*[:：]\s*)", "", text, flags=re.I)
        named = re.search(r"[\u3400-\u9fff]", value) or re.search(r"\bbuff\b", text, re.I)
        return bool(SHORT_NAME.fullmatch(value) and named and
                    not (SOCIAL.fullmatch(value) or SHORT_CHAT.match(value) or DETAIL.match(value) or
                         HANDLED.match(value) or QUOTED.match(value) or NEW_TOPIC.match(value) or feedback_signal(value)))

    def add(self, row, now):
        self.supplements.append(row)
        self.touched = now
        self.revision += 1
        self.waiting_for = ""


@dataclass(frozen=True)
class DraftUpdate:
    case: FeedbackCase
    revision: int
    lines: tuple
    root_index: int
    joined: bool = False

    @property
    def followup(self):
        return self.revision > 1 and not self.joined


class Timeline:
    def __init__(self):
        self.previous = None
        self.source = None
        self.last_visible_latest = True
        self.messages = deque(maxlen=100)
        self.seen = OrderedDict()
        self.new_text_count = 0
        self.unverified_followups = 0
        self.posted = []
        self.security_alerts = []
        self.open_cases = OrderedDict()
        self.shared_questions = OrderedDict()
        self.analysis = deque(maxlen=600)

    def ingest(self, rows, latest=True, source="ocr"):
        self.new_text_count = 0
        self.unverified_followups = 0
        self.posted = []
        self.security_alerts = []
        if not rows:
            return []
        # OCR 和无障碍控件的消息编号不同。切换读取方式先建立基线，旧内容不重复弹窗。
        if latest and self.source != source:
            self.source = source
            self.previous = None
        keys = [row.key for row in rows]
        previous = self.previous
        if latest:
            self.previous = keys
        # 优先以旧画面末尾与新画面开头的连续气泡定位，避免重复文字把后续新消息吞进历史。
        overlap = next((n for n in range(min(len(previous or []), len(keys)), 0, -1)
                        if previous[-n:] == keys[:n]), 0)
        ending = overlap - 1
        if not overlap and previous and previous[-1] in keys:
            ending = keys.index(previous[-1])
        # 首帧和无重叠页面先作为历史。向上翻聊天时即使看见新文本也不冒充实时消息。
        unseen = {row.key: row for row in rows if row.key not in self.seen}
        for key, row in unseen.items():
            self.seen[key] = None
            self.messages.append(row)
        while len(self.seen) > 2400:
            self.seen.popitem(last=False)
        if not latest or previous is None or ending < 0:
            return []
        suffix = list(dict.fromkeys(keys[ending + 1:]))
        jobs = []
        for key in suffix:
            if key not in unseen:
                continue
            row = unseen[key]
            # 每条新消息先留下轻量分析记录，便于审计“为什么回复/为什么跳过”。
            staff = bool(row.outgoing or STAFF_NAME.search(row.display or ""))
            security = security_signal(row.text, staff=staff)
            signal = feedback_signal(row.text) if not staff else ""
            kind = message_kind(row.text, staff=staff, security=security)
            action = ("context" if staff else "security" if security in ("scam", "ad")
                      else "candidate" if signal else "skip")
            self.analysis.append({
                "text": row.text[:300], "sender": row.sender, "display": row.display,
                "kind": kind, "signal": signal, "security": security, "action": action,
                "at": time.time(),
            })
            # 本机账号和群内其他客服账号的发言只作为上下文，不生成新的玩家问题卡。
            if staff:
                self.posted.append(row)
                continue
            if security in ("scam", "ad"):
                # 广告和诈骗不进入客服答复队列，只提醒客服人工核实。
                self.security_alerts.append({
                    "kind": security, "group": self.source, "sender": row.sender,
                    "display": row.display or "昵称待核对", "text": row.text[:500],
                    "evidence": row.evidence,
                })
                continue
            self.new_text_count += 1
            before = list(self.messages)
            position = next(i for i in range(len(before) - 1, -1, -1) if before[i].key == key)
            related = before[:position]
            update = self.track_feedback(row, related)
            if update:
                jobs.append(update)
        return jobs

    def answer_target(self, staff_message):
        """把客服发言配对到最近一条玩家反馈，供实时回复样本使用。

        只做本机时间窗内的弱配对，不把它当成唯一事实；真正的答复仍由模型核对。
        """
        now = time.monotonic()
        candidates = [case for case in self.open_cases.values()
                      if case.original.sender and now - case.touched <= 900]
        if candidates:
            case = max(candidates, key=lambda item: item.touched)
            question = case.original.text
            if case.supplements:
                question = "；".join([question, *(row.text for row in case.supplements)])
            return {"question": question, "case": case.id, "sender": case.original.sender,
                    "confidence": 0.8 if now - case.touched <= 300 else 0.55}
        for row in reversed(self.messages):
            if row.key == staff_message.key or row.outgoing:
                continue
            if feedback_signal(row.text) and not STAFF_NAME.search(row.display or ""):
                return {"question": row.text, "case": "", "sender": row.sender, "confidence": 0.35}
        return None

    def track_feedback(self, row, related):
        now = time.monotonic()
        current = self.open_cases.get(row.sender) if row.sender else None
        body = LEADING_MENTION.sub("", row.text)
        followup = CONTINUES.match(body) and not NEW_TOPIC.match(body)
        question = feedback_signal(row.text)
        topic = "".join(c for c in body if c.isalnum())
        shared = self.shared_questions.get(topic) if row.sender and question == "question" and len(topic) >= 8 else None
        # 只把可识别的同一玩家、近期明确补充合并到已跟踪的问题，避免串别人的卡片。
        if current and (current.matches_requested_detail(body, now) or now - current.touched <= 300 and (
                followup or now - current.touched <= 120 and DETAIL.match(body))):
            current.add(row, now)
            chain = (current.original, *current.supplements)
            preceding = [item for item in related[-12:] if item.sender != row.sender][-6:]
        elif followup:
            # 找不到可核对的原提问人时保留消息上下文，避免把补充又弹成新问题。
            self.unverified_followups += 1
            return None
        elif shared and row.sender != shared.original.sender and now - shared.touched <= 180:
            # 文字完全一致的同一提问可以合并显示提问人；绝不把他人的内容当成原玩家补充。
            if row.sender in shared.joined:
                return None
            shared.joined[row.sender] = row.display or "昵称待核对"
            shared.revision += 1
            lines = tuple(item.data() for item in (shared.original, *shared.supplements))
            return DraftUpdate(shared, shared.revision, lines, 0, joined=True)
        elif question:
            current = FeedbackCase(row, now)
            chain = (row,)
            # 保持聊天时序，让指代问题能关联前面群友的回答，不把不同玩家的文字当成本人补充。
            preceding = related[-10:]
            if row.sender and question == "question" and len(topic) >= 8:
                self.shared_questions[topic] = current
                self.shared_questions.move_to_end(topic)
                if len(self.shared_questions) > 100:
                    self.shared_questions.popitem(last=False)
        else:
            return None
        if row.sender:
            self.open_cases[row.sender] = current
            self.open_cases.move_to_end(row.sender)
            if len(self.open_cases) > 100:
                self.open_cases.popitem(last=False)
        lines = tuple(item.data() for item in (*preceding, *chain))
        return DraftUpdate(current, current.revision, lines, len(preceding))


class WindowProbe:
    def __init__(self, peer):
        from background_chat import BackgroundChat
        from portable_capture import ChatScreen, geometry, recognize_nickname

        self.recognize, _ = make_transport(peer, "悬浮球只读探针")
        if peer is not None and (Path(peer) / "wx_windows.py").is_file():
            from wx_main import _geometry as geometry
            from wx_vision import _recognize as recognize_lines
        else:
            from portable_capture import recognize_lines
        self.screen = ChatScreen("悬浮球只读探针")
        self.background_chat = BackgroundChat()
        self.geometry = geometry
        self.recognize_lines = recognize_lines
        self.recognize_nickname = recognize_nickname
        self.user = self.screen.u
        self.user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user.GetAncestor.restype = wintypes.HWND
        self.user.GetTopWindow.argtypes = [wintypes.HWND]
        self.user.GetTopWindow.restype = wintypes.HWND
        self.user.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        self.user.GetWindow.restype = wintypes.HWND
        self.user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        self.frames = {}
        self.body_frames = {}
        self.texts = OrderedDict()
        self.names = OrderedDict()
        self.evidence = OrderedDict()
        self.indicators = OrderedDict()
        # 优先复用同事已装好的离线识别权重。缺依赖时沿用原来的 Windows OCR 批处理。
        packages = Path(peer) / ".venv/Lib/site-packages" if peer is not None else None
        if packages is not None and packages.is_dir() and str(packages) not in sys.path:
            sys.path.append(str(packages))
        try:
            from local_ocr import recognize_text
            self.recognize_local = recognize_text
        except ImportError:
            self.recognize_local = None

    def caption(self, hwnd):
        value = ctypes.create_unicode_buffer(512)
        self.user.GetWindowTextW(hwnd, value, len(value))
        return value.value

    def near_window(self, x, y, reach=24):
        """从可见窗口的前后关系中跳过本程序的球和光幕。"""
        pid, area = wintypes.DWORD(), wintypes.RECT()
        hwnd = self.user.GetTopWindow(None)
        # 普通非微信窗口遮住聊天正文时，不隔着窗口绑定后面的群。
        while hwnd:
            if self.user.IsWindowVisible(hwnd) and not self.user.IsIconic(hwnd):
                self.user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value != os.getpid() and self.user.GetWindowRect(hwnd, ctypes.byref(area)):
                    inside = area.left <= x < area.right and area.top <= y < area.bottom
                    close = area.left - reach <= x < area.right + reach and area.top - reach <= y < area.bottom + reach
                    if close:
                        caption = self.caption(hwnd)
                        authorized = caption and self.screen._identity(hwnd, (caption,))
                        if authorized:
                            return hwnd, (area.left, area.top, area.right, area.bottom)
                        if inside:
                            return None
            hwnd = self.user.GetWindow(hwnd, 2)
        return None

    def inspect_window(self, root):
        if not root:
            return None
        caption = self.caption(root)
        pid = self.screen._identity(root, (caption,)) if caption else None
        if not pid:
            return None
        _, name = self.frame(root, pid, caption, retain=False)
        if not name:
            raise RuntimeError("没有辨认到群名和成员数。请把球拖到打开的微信群聊天区。")
        return Group(root, pid, caption, name)

    def frame(self, hwnd, pid, caption, retain=True):
        if self.screen._identity(hwnd, (caption,)) != pid:
            self.screen.drop_capture(hwnd)
            raise GroupWindowChanged("原群窗口已关闭或隐藏 · 保留群绑定，重新打开后自动读取")
        if not self.screen.eligible(hwnd):
            self.screen.drop_capture(hwnd)
            raise RuntimeError("群窗口已最小化或隐藏 · 保留绑定，窗口恢复后自动读取")
        box = wintypes.RECT()
        self.user.GetClientRect(hwnd, ctypes.byref(box))
        if not (385 <= box.right <= 3840 and 240 <= box.bottom <= 2500):
            raise RuntimeError("微信聊天窗口尺寸太小或暂不可读")
        # 只复制目标窗口客户区，不发送按键，不修改聊天输入框。
        image = self.screen.capture(hwnd, box.right, box.bottom, retain=retain)
        if self.screen._identity(hwnd, (caption,)) != pid or not self.screen.eligible(hwnd):
            self.screen.drop_capture(hwnd)
            raise GroupWindowChanged("群窗口状态已变化 · 等待确认原群")
        dpi = self.user.GetDpiForWindow(hwnd) or 96
        if dpi != 96:
            image = image.resize((round(box.right * 96 / dpi), round(box.bottom * 96 / dpi)))
        top = 33
        if caption in MAIN_TITLES:
            _, top, _, split = self.geometry(image)
            image = image.crop((split, top, image.width, image.height))
            top = 0
        header = image.crop((8, top, max(110, image.width - 114), top + 42))
        stamp = hashlib.sha256(header.tobytes()).digest()
        previous = self.frames.get(hwnd)
        if previous and previous[0] == stamp:
            return image, previous[1]
        text, match = self.read_header(header)
        if match:
            name = text[:match.start()].strip()
            # 独立窗口自身的准确标题可避免 OCR 混淆同形字和群标点。
            if caption not in MAIN_TITLES:
                name = caption.strip()
        else:
            name = ""
        self.frames[hwnd] = (stamp, name)
        if len(self.frames) > 32:
            self.frames.pop(next(iter(self.frames)))
        return image, name

    def find_group(self, name, skip=None):
        # 先重新绑定唯一的独立群窗口，其次在已打开的微信主窗用群名与成员数确认。
        key = title_key(name)
        exact_group = self.screen._candidates((), title_match=lambda caption: title_key(caption) == key)
        for candidates in (exact_group, self.screen._candidates(MAIN_TITLES)):
            matches = []
            for hwnd, pid in candidates:
                if (hwnd, pid) == skip:
                    continue
                try:
                    caption = self.caption(hwnd)
                    if caption not in MAIN_TITLES and title_key(caption) == key and self.user.IsIconic(hwnd):
                        group = Group(hwnd, pid, caption, caption)
                        self.read_minimized(group)
                    elif self.screen.eligible(hwnd):
                        group = self.inspect_window(hwnd)
                    else:
                        continue
                except (RuntimeError, OSError, ValueError):
                    continue
                if group and title_key(group.name) == key:
                    matches.append(group)
            if matches:
                return matches[0] if len(matches) == 1 else None
        return None

    def read_bound(self, group):
        try:
            messages, latest, source = self.read_current(group)
        except GroupWindowChanged:
            replacement = self.find_group(group.name, skip=(group.hwnd, group.pid))
            if replacement is None:
                raise
            group = replacement
            messages, latest, source = self.read_current(group)
        return group, messages, latest, source

    def read_current(self, group):
        if group.caption not in MAIN_TITLES and self.user.IsIconic(group.hwnd):
            return self.read_minimized(group), True, "uia"
        messages, latest = self.read(group)
        return messages, latest, "ocr"

    def read_minimized(self, group):
        self.screen.drop_capture(group.hwnd)
        if self.screen._identity(group.hwnd, (group.caption,)) != group.pid:
            raise GroupWindowChanged("原群窗口已变化 · 等待微信重新打开原群")
        rows = self.background_chat.read(group.hwnd, group.pid)
        if self.screen._identity(group.hwnd, (group.caption,)) != group.pid or not self.user.IsIconic(group.hwnd):
            raise GroupWindowChanged("群窗口状态已变化 · 等待确认原群")
        messages = []
        for row in rows:
            text = clean(row["text"])
            if text:
                fingerprint = hashlib.sha256(f'{row["id"]}\0{text}'.encode("utf8")).hexdigest()
                # 微信最小化控件未提供作者。匿名消息可以分析，不能冒充同一玩家的补充。
                messages.append(Message(text, "", fingerprint))
        return messages

    def read_header(self, header):
        # 在线人数变化会刷新标题。优先复用正文的中文模型，避免群仍在原窗口时因人数误读而中断采集。
        if self.recognize_local:
            try:
                text, _ = self.recognize_local(ocr_image(header))
                text = clean(text)
                if match := member_marker(text):
                    return text, match
            except (RuntimeError, OSError, ImportError):
                self.recognize_local = None
        text = clean(self.recognize(header))
        return text, member_marker(text)

    def read(self, group):
        image, name = self.frame(group.hwnd, group.pid, group.caption)
        if not name:
            raise RuntimeError("暂未辨认到群标题 · 等待微信画面恢复")
        if title_key(name) != title_key(group.name):
            raise GroupWindowChanged("当前显示的是另一会话 · 保留群绑定，原群打开后自动读取")
        stamp = hashlib.sha256(image.crop((0, 84, image.width, image.height - 68)).tobytes()).digest()
        previous = self.body_frames.get(group.hwnd)
        if previous and previous[0] == stamp:
            return previous[1], previous[2]
        regions = incoming_regions(image, details=True)
        uncached = [(crop, key) for _, crop, _, key, _, _ in regions if key not in self.texts]
        if uncached:
            self.read_bubbles(uncached)
        messages = []
        for _, _, sender, key, name_crop, receipt in regions:
            text, alternate, uncertain = self.texts.get(key, ("", "", False))
            if not text:
                continue
            nick = self.read_name(sender, name_crop) if name_crop else ""
            # 微信名称可重名，头像也可能共用。续答使用头像与高置信昵称的组合。
            identity = sender if sender == "desktop-account" else (
                hashlib.sha256(f"{sender}\0{nick}".encode("utf8")).hexdigest() if sender and nick else "")
            # 截图留在内存直到发起新草稿，同屏未变化时整帧结果复用。
            evidence_key = key, nick
            screenshot = self.evidence.get(evidence_key)
            if screenshot is None:
                buffer = BytesIO()
                receipt.save(buffer, format="PNG")
                screenshot = self.evidence[evidence_key] = buffer.getvalue()
            self.evidence.move_to_end(evidence_key)
            messages.append(Message(text, identity, key, alternate, uncertain, nick, screenshot))
        while len(self.texts) > 600:
            self.texts.popitem(last=False)
        while len(self.evidence) > 180:
            self.evidence.popitem(last=False)
        latest = self.at_latest(image)
        self.body_frames[group.hwnd] = (stamp, messages, latest)
        if len(self.body_frames) > 32:
            self.body_frames.pop(next(iter(self.body_frames)))
        return messages, latest

    def read_name(self, sender, crop):
        if not sender or crop.height < 13:
            return ""
        key = sender, hashlib.sha256(crop.tobytes()).digest()
        if key in self.names:
            self.names.move_to_end(key)
            return self.names[key]
        text = ""
        try:
            reader = self.recognize_local or self.recognize_nickname
            value, score = reader(ocr_image(crop))
            value = clean(value)
            if score >= .88 and 1 <= len(value) <= 30 and re.search(r"[\w\u3400-\u9fff]", value):
                text = value
        except (RuntimeError, OSError, ImportError, ValueError):
            pass
        self.names[key] = text
        if len(self.names) > 600:
            self.names.popitem(last=False)
        return text

    def read_bubbles(self, crops):
        first, scores = {}, {}
        if self.recognize_local:
            try:
                for crop, key in crops:
                    text, scores[key] = self.recognize_local(ocr_image(crop))
                    first[key] = clean(text)
            except (RuntimeError, OSError, ImportError):
                self.recognize_local = None
                first.clear()
        if first:
            # 高置信短句只识别一次。低分、疑似漏字、以及提问里影响答案的数字才用另一引擎复核。
            needs_check = [(crop, key) for crop, key in crops if not first[key] or scores[key] < .91 or
                           SUSPECT_OCR.search(first[key]) or (feedback_signal(first[key]) and re.search(r"\d", first[key]))]
            second = recognize_bubbles(needs_check, self.recognize_lines)
        else:
            first = recognize_bubbles(crops, self.recognize_lines)
            needs_check = [(crop, key) for crop, key in crops if crop.width <= 760 and (
                not first[key] or feedback_signal(first[key]) or MENTION.match(first[key]) or
                CONTINUES.match(first[key]) or DETAIL.match(first[key]))]
            second = recognize_bubbles(needs_check, self.recognize_lines, verify=True)
        for key, primary in first.items():
            text, alternate = ocr_variants(primary, second.get(key, ""))
            self.texts[key] = text, alternate, bool(alternate or SUSPECT_OCR.search(text) or
                                                  scores.get(key, 1) < .91 and not second.get(key))

    def at_latest(self, image):
        # 顶部的向上未读按钮可与最新页同时存在。只看聊天区靠下的回到最新提示。
        top = max(140, image.height - 325)
        bottom = image.height - 75
        if bottom <= top:
            return True
        region = image.crop((max(0, image.width - 170), top, image.width - 7, bottom))
        pixels = np.asarray(region.convert("RGB")).astype(np.int16)
        green = (pixels[:, :, 1] - pixels[:, :, 0] > 25) & (pixels[:, :, 1] - pixels[:, :, 2] > 10)
        if not 20 <= np.count_nonzero(green) <= 3200:
            return True
        stamp = hashlib.sha256(region.tobytes()).digest()
        if stamp not in self.indicators:
            text = "".join(self.recognize(region).split())
            # 低分辨率绿色文字常只认出“746条新”，下方位置和数字前缀已能识别这个按钮。
            self.indicators[stamp] = not bool(re.search(r"回到最新|[0-9OlIS]{1,6}条(?:新|未读)", text))
            if len(self.indicators) > 24:
                self.indicators.popitem(last=False)
        return self.indicators[stamp]
