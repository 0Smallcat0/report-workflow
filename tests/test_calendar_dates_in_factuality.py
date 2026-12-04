import tempfile
import unittest
from pathlib import Path

from report_workflow.draft_check import FOUND, NOT_FOUND, check_draft, checkable_sentences, load_source
from report_workflow.nodes.factuality_check import (
    _content_overlap_findings,
    _extract_numbers_with_unit,
    date_spans,
    states_date,
)


def _number_findings(claim_text, evidence):
    return [key for key, _message in _content_overlap_findings({"claim_text": claim_text}, evidence) if key[0] == "number"]


def _evidence(content, file_name="notes.md", title=""):
    return {
        "content": content,
        "source_file_name": file_name,
        "citation": {"title": title},
        "block_type": "paragraph",
    }


class DateReadingTests(unittest.TestCase):
    def test_spellings_of_one_day(self):
        for text in ("12/4", "12月4日", "12月4號", "2026/12/04", "2026-12-04", "2026.12.04", "2026 年 12 月 4 日"):
            with self.subTest(text=text):
                self.assertTrue(states_date(text, (None, 12, 4)))
                self.assertFalse(states_date(text, (None, 12, 5)))

    def test_year_must_agree_when_both_give_one(self):
        self.assertTrue(states_date("2026-12-04_完整逐字稿.md", (2026, 12, 4)))
        self.assertFalse(states_date("2025-12-04", (2026, 12, 4)))
        self.assertTrue(states_date("12/4 課堂", (2026, 12, 4)))

    def test_24_7_and_fractions_in_context_are_not_dates(self):
        self.assertEqual(date_spans("staffed 24/7"), [])
        for text in ("比例為 3/4", "3/4 的比例", "ratio is 3/4", "3/4 杯"):
            with self.subTest(text=text):
                self.assertEqual(date_spans(text), [])

    def test_number_reader_still_reads_date_digits(self):
        # FS compares claim and sentence with the same reader, so a date must
        # read the same on both sides (2025 年 1 月 vs 2025 年 1 月 20 日).
        self.assertEqual([n for n, _ in _extract_numbers_with_unit("12/4 上課")], ["12", "4"])


class FactualityDateTests(unittest.TestCase):
    def test_date_stated_by_the_source_file_name_is_supported(self):
        evidence = _evidence("講者今天講類器官與器官晶片。", file_name="2026-12-04_完整逐字稿.md")
        self.assertEqual(_number_findings("12/4 講者講類器官與器官晶片。", evidence), [])

    def test_date_stated_by_the_citation_title_is_supported(self):
        evidence = _evidence("講者今天講類器官與器官晶片。", title="實驗動物學 12/4 課堂錄音逐字稿")
        self.assertEqual(_number_findings("12/4 講者講類器官與器官晶片。", evidence), [])

    def test_date_nothing_states_is_still_caught(self):
        evidence = _evidence("講者今天講類器官與器官晶片。", file_name="2026-12-04_完整逐字稿.md")
        self.assertTrue(_number_findings("12/11 講者講類器官與器官晶片。", evidence))

    def test_fraction_is_still_checked(self):
        evidence = _evidence("有三分之二的樣本存活。")
        self.assertTrue(_number_findings("存活比例為 3/4。", evidence))

    def test_date_with_another_year_is_caught(self):
        evidence = _evidence("講者今天講類器官。", file_name="2026-12-04_完整逐字稿.md")
        self.assertTrue(_number_findings("2025-12-04 講者講類器官。", evidence))


class CheckDraftDateTests(unittest.TestCase):
    def _source(self, name, text):
        folder = Path(tempfile.mkdtemp())
        path = folder / name
        path.write_text(text, encoding="utf-8")
        return load_source(path)

    def test_date_found_in_the_file_name(self):
        source = self._source("2026-12-04_完整逐字稿.md", "[00:01:00] 今天講類器官，做了 5 次。\n")
        results, _ = check_draft(["12/4 上課講類器官，做了 5 次。"], [source])
        self.assertEqual(results[0].status, FOUND)
        self.assertTrue(any("file name" in item.message for item in results[0].items))

    def test_date_found_in_the_text(self):
        source = self._source("notes.md", "2026年12月4日的課講類器官。\n")
        results, _ = check_draft(["12/4 上課講類器官。"], [source])
        self.assertEqual(results[0].status, FOUND)

    def test_date_no_source_states_is_not_found(self):
        source = self._source("2026-12-04_完整逐字稿.md", "今天講類器官。\n")
        results, _ = check_draft(["9/18 上課講類器官。"], [source])
        self.assertEqual(results[0].status, NOT_FOUND)

    def test_sentence_with_only_a_date_is_checked(self):
        sentences, _ = checkable_sentences(["2026-12-04 上課。"])
        self.assertEqual(len(sentences), 1)
        self.assertEqual(sentences[0].figures, [])


if __name__ == "__main__":
    unittest.main()
