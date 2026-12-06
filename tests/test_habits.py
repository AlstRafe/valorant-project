"""時間帯と連戦（valtracker/habits.py）。"""

import unittest
from datetime import UTC, datetime, timedelta

from valtracker import habits


def row(at: datetime, won: bool | None, kills: int = 10, deaths: int = 10, minutes: int = 35) -> dict:
    return {
        "started": at,
        "standard": True,
        "length": minutes * 60000,
        "line": {"kills": kills, "deaths": deaths},
        "result": {"won": won},
    }


class HabitsTest(unittest.TestCase):
    def test_too_few_matches_say_nothing(self):
        start = datetime(2026, 12, 1, 12, tzinfo=UTC)
        rows = [row(start + timedelta(hours=index), True) for index in range(habits.ENOUGH - 1)]
        self.assertIsNone(habits.habits(rows, 9))

    def test_sessions_slots_days_and_tilt(self):
        rows = []
        # 3 日、日本時間 20 時から 5 試合ずつ続けて: 最初の 2 試合は勝ち、あとは負け
        for day in range(3):
            begin = datetime(2026, 12, 1 + day, 11, tzinfo=UTC)  # 日本時間 20:00
            for number in range(5):
                rows.append(row(begin + timedelta(minutes=40 * number), number < 2, kills=15 if number < 2 else 5))
        rows.append(row(datetime(2026, 12, 5, 11, tzinfo=UTC), None))  # 引き分けは数えない
        rows.reverse()  # 新しい順で来る
        found = habits.habits(rows, 9)
        self.assertEqual(found["games"], 15)
        self.assertEqual(found["win_rate"], 40)
        self.assertEqual(found["slots"][3]["games"], 15)  # 18〜24 時
        self.assertEqual([cell["games"] for cell in found["nth"]], [3, 3, 3, 3, 3])
        self.assertEqual(found["nth"][0]["win_rate"], 100)
        self.assertEqual(found["drop"], 3)
        self.assertTrue(found["tilt"])
        self.assertEqual(found["after"]["loss"]["win_rate"], 0)
        # 曜日: 12/1 は火曜日
        self.assertEqual(found["days"][1]["games"], 5)
        self.assertIsNone(found["best_slot"])  # 1 つの時間帯しかない

    def test_visitor_clock_moves_the_hour(self):
        begin = datetime(2026, 12, 1, 23, tzinfo=UTC)  # UTC 23 時 = 日本時間 8 時
        rows = [row(begin + timedelta(minutes=30 * index), True) for index in range(12)]
        japan = habits.habits(rows, 9)
        utc = habits.habits(rows, 0)
        self.assertGreater(japan["slots"][1]["games"], 0)
        self.assertNotEqual([cell["games"] for cell in japan["slots"]], [cell["games"] for cell in utc["slots"]])

    def test_a_long_gap_starts_a_new_session(self):
        begin = datetime(2026, 12, 1, 12, tzinfo=UTC)
        rows = [row(begin + timedelta(hours=3 * index), index % 2 == 0) for index in range(12)]
        found = habits.habits(rows, 9)
        self.assertEqual(found["nth"][0]["games"], 12)
        self.assertIsNone(found["drop"])


if __name__ == "__main__":
    unittest.main()
