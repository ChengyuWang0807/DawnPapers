"""普通卡按单次请求计数。"""

import unittest

from dawn_papers.service import remaining_cards


class CountTests(unittest.TestCase):
    def test_repeated_batches(self):
        count = remaining_cards(10)
        for expected in (20, 30):
            count += remaining_cards(10)
            self.assertEqual(count, expected)

    def test_retry_only_fills_missing_cards(self):
        self.assertEqual(remaining_cards(10, saved=7), 3)
        self.assertEqual(remaining_cards(10, saved=10), 0)
