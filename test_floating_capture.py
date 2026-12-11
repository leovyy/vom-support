"""群反馈去噪、跟进和卡片去重回归。不会打开微信或控制桌面。"""

from collections import OrderedDict, deque
from types import SimpleNamespace
import unittest

from floating_capture import Message, Timeline, feedback_signal, ocr_variants
from floating_support import FloatingBall


class GroupFollowup(unittest.TestCase):
    def test_question_and_noise(self):
        for text in ("效果如何呀？能加多少防御攻击", "@客服 快捷键点不了", "这个去冰风谷哪里转",
                     "交易失败，东西从包里消失了", "Windows win-2026121101，经验印章II 的 Buff 倒计时卡在一分钟不动。"):
            self.assertTrue(feedback_signal(text), text)
        for text in ("@客服 收到", "@客服 在吗？", "可能会掉线", "已解决", "没有闪退", "群公告：遇到异常怎么办？"):
            self.assertFalse(feedback_signal(text), text)
        self.assertEqual(feedback_signal("缺个红名模式"), "suggestion")

    def test_name_only_rejoins_without_copy_or_click(self):
        timeline = Timeline()
        old = Message("先等等", "someone")
        original = Message("能加多少防御攻击", "player")
        self.assertFalse(timeline.ingest([old]))
        first, = timeline.ingest([old, original])
        strangers = Message("战神祝福", "someone")
        name = Message("守护之光", "player")
        first.case.expect_detail("你说的 Buff 叫什么？我帮你查下加成。")
        self.assertFalse(timeline.ingest([old, original, strangers]))
        second, = timeline.ingest([original, strangers, name])
        self.assertIs(first.case, second.case)
        self.assertEqual(second.revision, 2)
        self.assertEqual(second.lines[second.root_index]["text"], original.text)
        self.assertEqual(second.lines[-1]["text"], name.text)
        self.assertFalse(timeline.ingest([original, strangers, name]))
        unrelated, = timeline.ingest([strangers, name, Message("这个地图还有什么 BOSS？", "player")])
        self.assertNotEqual(first.case.id, unrelated.case.id)

    def test_browsing_and_ocr_disagreement(self):
        timeline = Timeline()
        old = Message("有人在吗", "other")
        self.assertFalse(timeline.ingest([old]))
        self.assertFalse(timeline.ingest([Message("这个怎么打？", "player")], latest=False))
        self.assertFalse(timeline.ingest([old]))
        self.assertEqual(ocr_variants("效果如何呀？能加多少防御攻击", "效果如何呀?日多少防御攻击"),
                         ("效果如何呀？能加多少防御攻击", "效果如何呀?日多少防御攻击"))

    def test_multi_player_question_and_own_reply_are_distinct(self):
        timeline = Timeline()
        before = Message("聊天基线", "old")
        first_line = Message("这个道具在哪里买的呀", "one", display="玩家甲")
        second_line = Message("这个道具在哪里买的呀？", "two", display="玩家乙")
        own = Message("打开商城的消耗品页。", "desktop-account")
        self.assertFalse(timeline.ingest([before]))
        first, = timeline.ingest([before, first_line])
        joined, = timeline.ingest([first_line, second_line])
        self.assertIs(joined.case, first.case)
        self.assertEqual(joined.case.people(), ["玩家甲", "玩家乙"])
        self.assertFalse(joined.followup)
        self.assertFalse(timeline.ingest([second_line, own]))
        self.assertEqual(timeline.posted, [own])

    def test_draft_is_refreshed_without_entrance(self):
        timeline = Timeline()
        root = Message("能加多少防御攻击", "player")
        first = timeline.track_feedback(root, [])
        ball = object.__new__(FloatingBall)
        ball.groups, ball.cards, ball.alerts = {"group": (None, timeline)}, OrderedDict(), deque()
        # 本夹具直接构造对象，补齐正常启动时初始化的项目会话编号。
        ball.project_generation = 0
        ball.unread_updates = OrderedDict()
        ball.panel = SimpleNamespace(winfo_viewable=lambda: True)
        events, redraw, updates = [], [], []
        ball.record = lambda event, **fields: events.append((event, fields))
        ball.show_panel = lambda **_: redraw.append(True)
        ball.refresh_card = updates.append
        key = "group", first.case.id
        ball.finish_draft(key, timeline, "group", first, dict(kind="ask", reply="这个 Buff 叫什么？请发技能名字。", modelCompleted=True))
        ball.displayed_card = old = ball.cards[key]
        second = timeline.track_feedback(Message("守护之光", "player"), [root])
        ball.finish_draft(key, timeline, "group", second, dict(kind="reply", reply="按本服实际规则核对。", modelCompleted=True))
        self.assertIs(ball.cards[key], old)
        self.assertEqual(redraw, [True])
        self.assertEqual(updates, [old])
        self.assertEqual([(name, data["popup"]) for name, data in events],
                         [("draft_shown", True), ("draft_updated", False)])


if __name__ == "__main__":
    unittest.main()
