"""Tests for the cleanup rule."""

import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cleanup import FREED, generations, to_delete  # noqa: E402

NOW = dt.datetime(2026, 12, 13, 12, 0)


def gens(n_old, n_recent):
    """n_old generations 30+ days ago, then n_recent in the last days."""
    old = [(i + 1, NOW - dt.timedelta(days=60 - i)) for i in range(n_old)]
    recent = [(n_old + i + 1, NOW - dt.timedelta(hours=10 * (n_recent - i))) for i in range(n_recent)]
    return old + recent


class Rule(unittest.TestCase):
    def test_parse(self):
        listing = "  153   2026-12-10 18:35:17   \n  219   2026-12-13 08:45:14   (current)\nerror: noise\n"
        self.assertEqual([n for n, _ in generations(listing)], [153, 219])

    def test_keeps_newest_recent_current_booted(self):
        g = gens(20, 5)  # 1..20 old, 21..25 recent
        drop = to_delete(g, keep={3}, now=NOW, low_disk=False)
        # newest 10 = 16..25 (recent 21..25 are inside them); booted 3 kept
        self.assertEqual(drop, [1, 2] + list(range(4, 16)))

    def test_one_per_recent_day_beyond_ten(self):
        g = gens(5, 15)  # 6..20 recent, 10 h apart; the newest 10 are 11..20
        # of 6..10 (outside the newest 10) only each day's last stays
        days = {}
        for n, t in g[5:10]:
            days[t.date()] = n
        expected = [1, 2, 3, 4, 5] + [n for n, _ in g[5:10] if n not in days.values()]
        self.assertEqual(to_delete(g, keep=set(), now=NOW, low_disk=False), expected)

    def test_many_builds_a_day_keep_one_each(self):
        # 40 builds over 2 days (every 72 min), then nothing: newest 10 + the last of each day
        g = [(i + 1, NOW - dt.timedelta(minutes=72 * (40 - i))) for i in range(40)]
        drop = to_delete(g, keep=set(), now=NOW, low_disk=False)
        last_of_day = {}
        for n, t in g:
            last_of_day[t.date()] = n
        kept = set(range(31, 41)) | set(last_of_day.values())
        self.assertEqual(drop, [n for n, _ in g if n not in kept])
        self.assertLessEqual(40 - len(drop), 13)

    def test_low_disk_drops_the_days(self):
        g = gens(5, 15)
        self.assertEqual(to_delete(g, keep={20}, now=NOW, low_disk=True), list(range(1, 11)))

    def test_freed(self):
        m = FREED.search("deleting unused links...\n1234 store paths deleted, 5.67 GiB freed\n")
        self.assertEqual((m.group(1), m.group(2)), ("1234", "5.67 GiB"))


if __name__ == "__main__":
    unittest.main()
