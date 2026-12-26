"""只算普通卡，不启动采集或模型。"""

import unittest

from dawn_papers.service import remaining_cards


class CountTests(unittest.TestCase):
    def test_issue_limit_is_independent_of_batch_size(self):
        for limit, first, total in [(None, 10, 20), (15, 10, 15), (4, 4, 4)]:
            with self.subTest(limit=limit):
                count = remaining_cards(10, published=0, issue_limit=limit)
                self.assertEqual(count, first)
                count += remaining_cards(10, published=count, issue_limit=limit)
                self.assertEqual(count, total)

    def test_retry_keeps_original_target_and_observes_current_limit(self):
        target = remaining_cards(10, published=10, issue_limit=15)
        self.assertEqual(target, 5)
        for published, limit, left in [(12, 15, 3), (12, None, 3), (14, 15, 1),
                                       (15, 15, 0), (15, 9, 0)]:
            with self.subTest(published=published, limit=limit):
                self.assertEqual(remaining_cards(target, published=published,
                                                 issue_limit=limit, saved=2), left)
        self.assertEqual(remaining_cards(10, published=17, issue_limit=None, saved=7), 3)
