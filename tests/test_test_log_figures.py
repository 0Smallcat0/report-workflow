"""A Chinese report about a program restates figures that its English test log prints.

Found writing the final-project report of a WinForms course (2026-11-28): the
log says "ALL PASSED (131 checks)", "34812 poses, worst error 1.17E-013" and
"minimum transmission angle 41.752 deg", and the sentences say 131 項,
34,812 個姿態, 1.17×10⁻¹³ and 41.752°. Every one of these was refused as a
different unit or a figure the evidence does not state, so the claim had to be
cut down to wording with no number in it.
"""
import unittest

from report_workflow.nodes.factuality_check import (
    _check_content_overlap,
    _units_match,
    numbers_with_spans,
)


class TestLogFigureTests(unittest.TestCase):
    def test_english_count_nouns_are_generic_counters(self):
        self.assertTrue(_units_match("項", "checks"))
        self.assertTrue(_units_match("個", "poses"))
        self.assertFalse(_units_match("項", "m"))

    def test_deg_and_degree_sign_are_one_unit(self):
        self.assertTrue(_units_match("°", "deg"))
        self.assertTrue(_units_match("度", "°"))
        self.assertFalse(_units_match("°", "m"))

    def test_times_ten_to_a_superscript_power_reads_as_e_notation(self):
        self.assertEqual(numbers_with_spans("最大誤差 1.17×10⁻¹³ 單位")[1][0][0], "1.17E-13")
        self.assertEqual(numbers_with_spans("3 x 10^-5 m")[1][0][:2], ("3E-5", "m"))
        self.assertEqual(numbers_with_spans("2 × 10 組")[1][0][0], "2")  # a product, not a power

    def test_chinese_claim_meets_the_english_log(self):
        evidence = {"content": "loop closure: 34812 poses, worst error 1.17E-013\nALL PASSED (131 checks)"}
        claim = {"claim_text": "迴路閉合測試共 34,812 個姿態，最大誤差 1.17×10⁻¹³；自我測試 131 項全過。"}
        self.assertEqual(_check_content_overlap(claim, evidence), [])
        wrong = {"claim_text": "迴路閉合測試共 34,812 個姿態，最大誤差 1.17×10⁻¹²。"}
        self.assertTrue(_check_content_overlap(wrong, evidence))


if __name__ == "__main__":
    unittest.main()


class TitleBreakOptionTests(unittest.TestCase):
    """title_break=False keeps a no-TOC document's body on the title page."""

    def test_no_toc_title_break_default_still_breaks(self):
        from report_workflow.nodes.docx_render import _toc_openxml_block

        self.assertNotEqual(_toc_openxml_block("zh", page_break_before=True, include_toc=False), "")

    def test_no_toc_without_title_break_emits_nothing(self):
        from report_workflow.nodes.docx_render import _toc_openxml_block

        self.assertEqual(
            _toc_openxml_block("zh", page_break_before=True, include_toc=False, title_break=False), ""
        )
