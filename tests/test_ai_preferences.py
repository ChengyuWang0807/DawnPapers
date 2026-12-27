"""本地偏好、模型改判方向与缓存复核。只用合成候选和模拟返回。"""

import unittest

from dawn_papers import ai, ai_rank
from test_ai_recommendation import candidate, chosen, context, written


def simulate(fn, rows, result, ctx):
    return fn(rows, ctx, progress=lambda _: None, cancelled=lambda: False,
              runner=lambda *args, **kwargs: (result, {}))


class PreferenceTests(unittest.TestCase):
    def test_natural_prefix_and_list_scope(self):
        for phrase in ("我不看", "我不想看", "请不要推荐", "我最近不看"):
            pref = phrase + "语音合成、视频生成"
            self.assertEqual(ai._preference_summary(pref), "不看 语音合成、视频生成")
            rows = [candidate("a", "语音合成"), candidate("b", "视频生成"), candidate("c", "TTS")]
            self.assertFalse(ai.rank(rows, context(research_preference=pref)))
        self.assertEqual(ai._preference_summary("我不看语音合成、视频生成，但关注强化学习"),
                         "不看 语音合成、视频生成。偏重 强化学习")
        pref = "优先看强化学习，暂时不看纯量化"
        self.assertEqual(ai._preference_summary(pref), "不看 纯量化。偏重 强化学习")
        rows = [candidate("pure", "纯量化"), candidate("other", "强化学习与量化联合训练")]
        self.assertEqual([c["event_id"] for c in ai.rank(rows, context(research_preference=pref))],
                         ["other"])

    def test_comma_list_inherits_intent_until_explicit_change_or_new_sentence(self):
        for pref, expected in (
            ("不看语音合成，视频生成", "不看 语音合成、视频生成"),
            ("不看语音合成，优先看视频生成", "不看 语音合成。偏重 视频生成"),
            ("优先看Agent，不看多模态", "不看 多模态。偏重 Agent"),
            ("少看语音合成, 视频生成；强化学习", "少看 语音合成、视频生成。偏重 强化学习"),
            ("不看语音合成。视频生成", "不看 语音合成。偏重 视频生成"),
            ("关注Agent，我对语音合成不感兴趣，视频生成", "少看 语音合成、视频生成。偏重 Agent"),
        ):
            with self.subTest(pref=pref):
                self.assertEqual(ai._preference_summary(pref), expected)

        rows = [candidate("other", "显存占用评估"), candidate("voice", "语音合成"),
                candidate("video", "视频生成")]
        for pref, expected in (("不看语音合成，视频生成", ["other"]),
                               ("不看语音合成，优先看视频生成", ["video", "other"])):
            ranked = ai.rank(rows, context(research_preference=pref))
            self.assertEqual([row["event_id"] for row in ranked], expected)

    def test_dislike_only_lowers_priority(self):
        rows = [candidate("voice", "语音合成"), candidate("other")]
        for pref in ("我希望少看语音合成", "我不喜欢语音合成", "不感兴趣：语音合成", "我对语音合成不感兴趣"):
            self.assertEqual(ai._preference_summary(pref), "少看 语音合成")
            self.assertEqual([x["event_id"] for x in ai.rank(rows, context(research_preference=pref))],
                             ["other", "voice"])

    def test_direction_change_cannot_bypass_exclusion_at_any_stage(self):
        ctx = context(research_preference="不看具身智能", topic="Agent", directions=[])
        blocked = dict(written("x"), direction="具身智能")
        row = candidate("x", ready=True, written=blocked, direction="Agent")
        pick = chosen("x", "y")
        pick["selected"][0]["direction"] = "具身智能"
        selected = simulate(ai.select, [row, candidate("y")], pick, ctx)
        self.assertEqual([r["event_id"] for r in selected["selected"]], ["y"])
        fresh = dict(written("x"), direction="模型训练")
        retried = simulate(ai.write_cards, [row], {"cards": [fresh]}, ctx)
        self.assertEqual([r["direction"] for r in retried["cards"]], ["模型训练"])
        row["written"] = None
        self.assertFalse(simulate(ai.write_cards, [row], {"cards": [blocked]}, ctx)["cards"])
        ctx["research_preference"] = "少看具身智能"
        self.assertTrue(simulate(ai.write_cards, [row], {"cards": [blocked]}, ctx)["cards"])

    def test_example_is_not_the_main_contribution(self):
        ctx = context(research_preference="我不看语音合成")
        row = candidate("x", "以语音合成为例测试显存优化", direction="模型训练", ready=True, written=None)
        card = dict(written("x"), direction="AI Infra")
        self.assertTrue(simulate(ai.write_cards, [row], {"cards": [card]}, ctx)["cards"])

    def test_word_boundaries(self):
        self.assertFalse(ai_rank._contains("training", "ai"))
        self.assertFalse(ai_rank._contains("agents", "agent"))
        self.assertTrue(ai_rank._contains("agent-harness", "agent"))
        self.assertTrue(ai_rank._contains("强化学习模型", "强化学习"))
