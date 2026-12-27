"""中文临时主题的同义词必须在粗排、选择、核验后写卡三个阶段保持一致。"""

import json
import unittest

from dawn_papers import ai, lookup
from test_ai_recommendation import candidate, chosen, context, written


class TopicTests(unittest.TestCase):
    def test_alias_survives_both_reranks(self):
        terms, _ = lookup._queries("检索增强生成论文")
        ctx = context(topic=terms[0], topic_aliases=terms[1:], directions=[])
        item = candidate("a", "Retrieval Augmented Generation", ready=True, written=None, excerpt="")
        rows = ai.rank([item], dict(ctx, topic=terms[1]))
        self.assertEqual(len(rows), 1)
        seen = []

        def runner(prompt, schema, *, cancelled):
            data = json.loads(prompt.splitlines()[-1])
            seen.append(data)
            return (chosen("a") if "target" in data else {"cards": [written("a")]}), {}

        options = dict(progress=lambda _: None, cancelled=lambda: False, runner=runner)
        result = ai.select(rows, ctx, **options)
        self.assertEqual(result["outcome"], "selected")
        self.assertEqual(seen[0]["topic"], terms[0])
        result = ai.write_cards(rows, ctx, **options)
        self.assertEqual([c["event_ids"] for c in result["cards"]], [["a"]])
        self.assertEqual(len(seen), 2)
        self.assertNotIn("topic_aliases", seen[1])

    def test_no_topic_no_alias_override_and_explicit_exclusions_remain(self):
        row = candidate("a", "Retrieval Augmented Generation", excerpt="")
        ctx = context(topic_aliases=["retrieval augmented generation"], directions=[])
        self.assertFalse(ai.rank([row], ctx))
        ctx.update(topic="检索增强生成", research_preference="不看 retrieval augmented generation")
        self.assertFalse(ai.rank([row], ctx))
        ctx.update(research_preference="")
        self.assertFalse(ai.rank([candidate("other", "Robot", excerpt="")], ctx))

    def test_third_alias_and_hyphenated_title_respect_local_exclusions(self):
        terms, _ = lookup._queries("搜广推论文")
        phrases = lookup.local_phrases(terms)
        ctx = context(topic=phrases[0], topic_aliases=phrases[1:], directions=[])
        rows = [candidate("a", "Neural ad ranking", excerpt=""),
                candidate("b", "Improved Ad-Ranking", excerpt=""),
                candidate("c", "Recommender Systems", excerpt=""),
                candidate("d", "Other topic", excerpt="")]
        self.assertEqual({c["event_id"] for c in ai.rank(rows, ctx)}, {"a", "b", "c"})
        only = ai.rank(rows, dict(ctx, research_preference="不看 ad ranking"))
        self.assertEqual([c["event_id"] for c in only], ["c"])
        self.assertFalse(ai.rank(rows, dict(ctx, research_preference="不看搜广推")))
