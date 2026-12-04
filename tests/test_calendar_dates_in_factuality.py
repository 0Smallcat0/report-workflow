import unittest

from report_workflow.draft_check import checkable_sentences
from report_workflow.nodes.factuality_check import _extract_numbers_with_unit


class CalendarDateNumberTests(unittest.TestCase):
    def test_dates_are_not_figures_but_nearby_measurements_are(self):
        for date in ("12/4", "12月4日", "2026/12/04", "2026-12-04", "2025 年 1 月 20 日"):
            with self.subTest(date=date):
                self.assertEqual(_extract_numbers_with_unit(f"{date} 記錄了 5 次"), [("5", "次")])

    def test_non_date_numbers_remain_checkable(self):
        self.assertEqual(_extract_numbers_with_unit("staffed 24/7"), [("24", ""), ("7", "")])
        self.assertEqual(_extract_numbers_with_unit("持續 3 個月"), [("3", "個月")])

    def test_fractions_with_context_remain_checkable(self):
        for text in ("比例為 3/4", "3/4 的比例", "ratio is 3/4", "3/4 杯"):
            with self.subTest(text=text):
                self.assertEqual([n for n, _ in _extract_numbers_with_unit(text)], ["3", "4"])

    def test_check_draft_uses_same_date_handling(self):
        sentences, _ = checkable_sentences(["12/4 上課記錄了 5 次。"])
        self.assertEqual(sentences[0].figures, [("5", "次")])
        self.assertEqual(checkable_sentences(["2026-12-04 上課。"])[0], [])


if __name__ == "__main__":
    unittest.main()
