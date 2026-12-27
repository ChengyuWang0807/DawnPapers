"""规划书 09、11：合成候选、临时库和确定性模型替身，不启动采集或 CLI。"""

from datetime import timedelta
import json
from unittest.mock import patch
import unittest

from dawn_papers import ai, ai_cli, collect, feedback, pipeline, publication, store
from test_ai_recommendation import candidate, chosen, context
from test_jobs import TempLibrary
from test_publication import entry


def row(key, title, **fields):
    return candidate(key, title, excerpt="", work_id="w-" + key, **fields)


def ids(rows):
    return [item["event_id"] for item in rows]


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(ai_cli, "run", side_effect=AssertionError("禁止真实调用")))
        self.enterContext(patch.object(collect, "fetch", side_effect=AssertionError("禁止联网")))

    def test_nine_directions_reach_selection_after_a_crowded_feed(self):
        rows = [row(f"a{i}", "Agent Harness") for i in range(25)]
        rows += [row("arch", "State Space Models", material="model"),
                 row("train", "Self-Play for Language Models", material="paper"),
                 row("reason", "Test-Time Scaling with a Verifier"),
                 row("infra", "Lower Inference Cost with KV Cache", material="project"),
                 row("memory", "RAG with Long-Term Memory"),
                 row("multi", "Video Generation via VLM"),
                 row("robot", "VLA for Robot Control"),
                 row("product", "Subscription Changes", material="product", kind="brief",
                     verification="verified")]
        ctx = context(allow_briefs=True)
        choices = pipeline._shortlist(ai.rank(rows, ctx), 20)
        payloads = []

        def none_eligible(prompt, schema, *, cancelled):
            payloads.append(json.loads(prompt.splitlines()[-1]))
            return chosen(queries=["open models"]), {"output_tokens": 9}

        outcome = ai.select(choices, ctx, progress=lambda _: None, cancelled=lambda: False, runner=none_eligible)
        # 有候选但无合格项，保留原因和补搜建议，不能变成模型失败或强行补齐。
        self.assertEqual((outcome["outcome"], outcome["selected"], outcome["queries"]),
                         ("no_match", [], ["open models"]))
        self.assertTrue(outcome["reason"])
        self.assertNotIn("warning", outcome)
        sent = payloads[0]["candidates"]
        self.assertEqual(len(sent), 20)
        expected = dict(arch="模型架构", train="模型训练", reason="模型推理", infra="AI Infra",
                        memory="上下文工程", multi="多模态", robot="具身智能", product="AI 产品")
        self.assertEqual({c["direction"] for c in sent}, set(store.DEFAULTS["directions"]))
        for item in sent:
            self.assertEqual(item["direction"], expected.get(item["event_id"], "Agent"))
        self.assertEqual({c["material"] for c in sent if c["event_id"] in ("arch", "infra")},
                         {"model", "project"})

    def test_ai_for_ai_and_harness_follow_the_main_contribution(self):
        rows = [row("teacher", "教师模型出题和打分"),
                row("design", "模型自动设计注意力结构"),
                row("retry", "Agent Harness for Tool Scheduling and Retries"),
                row("memory", "Agent Harness: Memory Retrieval and Context Compression")]
        ranked = {item["event_id"]: item for item in ai.rank(rows, context())}
        self.assertEqual({k: r["direction"] for k, r in ranked.items()},
                         dict(teacher="模型训练", design="模型架构", retry="Agent", memory="上下文工程"))
        for key in ("teacher", "design"):
            self.assertIn("AI for AI", ranked[key]["tags"])
        scoped = ai.rank(rows, context(topic="AI 训练 AI", directions=[]))
        self.assertEqual(set(ids(scoped)), {"teacher", "design"})
        self.assertEqual(set(ids(ai.rank(rows, context(topic="Agent Harness", directions=[])))),
                         {"retry", "memory"})

    def test_dismissal_penalizes_similar_work_without_hiding_other_agent_work(self):
        rows = [row("similar", "Agent Harness for Coding"), row("other", "Agent Tool Calling")]
        signal = dict(title="Agent Harness for Coding", interest="dismissed", direction="Agent")
        self.assertEqual(ids(ai.rank(rows, context(feedback=[signal]))), ["other", "similar"])
        self.assertEqual(ids(ai.rank(rows, context(feedback=[dict(signal, interest=None)]))),
                         ["similar", "other"])

    def test_new_focus_beats_many_old_votes_and_heat_at_equal_evidence(self):
        rows = [row("history", "Agent Harness", heat=990000), row("cost", "Lower Inference Cost"),
                row("reasoning", "Improved Reasoning Accuracy")]
        signals = [dict(title="Agent Harness", interest="interested", direction="Agent")] * 12
        ctx = context(feedback=signals)
        self.assertEqual(ids(ai.rank(rows, ctx))[0], "history")
        ctx["research_preference"] = "近期重点看推理成本"
        self.assertEqual(ids(ai.rank(rows, ctx))[0], "cost")
        ctx["research_preference"] = "近期重点看 Agent Harness"
        self.assertEqual(ids(ai.rank(rows, ctx))[0], "history")
        self.assertEqual(ai.rank([row("cn", "降低推理成本")], ctx)[0]["direction"], "AI Infra")

    def test_synthesis_example_and_spoof_detection_are_not_voice_generation(self):
        rows = [row("voice", "语音合成音色改进", heat=50000),
                row("infra", "以语音合成验证显存优化"),
                row("detect", "AASIST4 语音鉴伪：检测语音合成伪造", tags=["speech synthesis"])]
        less = ai.rank(rows, context(research_preference="少看语音合成"))
        self.assertEqual(ids(less)[-1], "voice")
        self.assertEqual(len(less), 3)
        excluded = ai.rank(rows, context(research_preference="不看语音合成"))
        self.assertEqual({c["event_id"]: c["direction"] for c in excluded},
                         {"infra": "AI Infra", "detect": "多模态"})

    def test_private_list_is_removed_before_splitting_preference_tags(self):
        prompts = []

        def capture(prompt, schema, *, cancelled):
            prompts.append(prompt)
            return chosen(), {}

        pref = "内部代号：SYNTH-A、SYNTH-B；私人备注：SYNTH-C。少看语音合成，关注 Agent Harness"
        ai.select([], context(research_preference=pref), progress=lambda _: None,
                  cancelled=lambda: False, runner=capture)
        summary = json.loads(prompts[0].splitlines()[-1])["preference"]
        self.assertNotIn("SYNTH", summary)
        self.assertIn("少看 语音合成", summary)
        self.assertIn("Agent Harness", summary)


class CrossDayTests(TempLibrary):
    def test_reappearing_complete_favorite_never_returns_in_offline_fallback(self):
        # 前日入刊且收藏，次日涨票重现。模拟跳过一天、重开资料库后 CLI 离线。
        old = row("old", "Agent Harness", ready=True, heat=1000000, url="https://example.org/old")
        other = row("other", "Agent Tool Use", ready=True, url="https://example.org/other")
        for item in (old, other):
            item["evidence"][0]["url"] = item["url"]
        later = (self.clock + timedelta(days=2)).date().isoformat()
        with store.open_library(self.folder, writable=True) as (db, _):
            publication.publish(db, self.folder, self.day, [entry("old")], [])
            feedback.update_feedback(db, "c-old", {"favorite": True}, {"favorite": 0}, "mark")
            publication.remember(db, later, [old, other], [])
        with store.open_library(self.folder) as (db, _):
            snap = publication.snapshot(db, later)
            rows = publication.pool(db, later, used=snap["used"])
        self.assertEqual(ids(rows), ["other"])
        self.assertEqual(snap["feedback"], [])
        with patch.object(ai_cli, "run", side_effect=TimeoutError):
            result = ai.select(rows, context(day=later), progress=lambda _: None, cancelled=lambda: False)
        self.assertEqual((result["outcome"], ids(result["selected"])), ("fallback", ["other"]))
