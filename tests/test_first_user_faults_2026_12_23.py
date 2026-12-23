"""What a first user tripped over with 4.42.0 (outside test, 2026-12-23), in the order it happened."""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from report_workflow.agent_wrapper import start_report_task
from report_workflow.derived_evidence import _formula_input
from report_workflow.nodes.docx_render import _escape_times_signs
from report_workflow.nodes.factuality_check import _extract_numbers_with_unit
from report_workflow.nodes.table_transform import _wide_time_to_series
from report_workflow.preflight import discover_features
from report_workflow.profiles import infer_report_profile

CJK = re.compile(r"[一-鿿]")
DECISIONS = {
    "confirmed_by_user": True,
    "install_decisions": {},
    "feature_decisions": {"web_research": "skip", "notebook_sync": "skip"},
}


class FirstUserTests(unittest.TestCase):
    def test_a_short_report_is_not_an_academic_paper(self):
        prompt = "write a short report on the library survey for the student council"
        self.assertEqual(infer_report_profile(prompt), "custom")
        self.assertEqual(infer_report_profile("write a short lab report on the pendulum"), "engineering_lab_report")
        self.assertEqual(infer_report_profile("write a paper on the library survey"), "academic_paper")

    def test_setup_questions_are_in_the_users_language(self):
        def words(language: str) -> str:
            discovery = discover_features(language=language)
            asked = " ".join(
                item["question"] + " ".join(field["hint"] for field in item["requires_user_input"])
                for item in discovery.agent_should_ask_user
            )
            return asked + " ".join(feature.name + feature.description for feature in discovery.features)

        self.assertNotRegex(words("en"), CJK)
        self.assertRegex(words("zh"), CJK)

    def test_start_report_says_at_once_what_would_stop_the_run_at_the_end(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            facts = Path(folder) / "facts.txt"
            facts.write_text(
                "The survey reached 180 students.\n34 percent found opening hours too short.\n"
                "The library opens at nine.\nIt closes at six.\nMost visits are in the afternoon.\n"
                "The council meets in May.\n",
                encoding="utf-8",
            )
            # The renderers are not on every machine that runs this; what is asked is.
            finder = patch("report_workflow.preflight._find_executable", return_value="/usr/bin/tool")
            with finder:
                result = start_report_task(
                    "write an academic paper on the library survey",
                    [{"path": str(facts), "role": "source_data"}],
                    output_dir=str(Path(folder) / "out"),
                    report_profile="academic_paper",
                    title="Library survey",
                    preflight_confirmed=True,
                    preflight_decisions=DECISIONS,
                    allow_degraded_render=True,
                )
        self.assertIn("message", result, result)
        for text in (result["message"], " ".join(result["warnings"])):
            self.assertIn("keywords (4-6 of them)", text)
            self.assertIn("cannot publish", text)
            self.assertIn('report_profile="custom"', text)

    def test_two_time_measurements_are_not_a_time_series(self):
        pendulum = [
            ["length_m", "time_10_periods_s", "period_s"],
            ["0.20", "9.01", "0.901"], ["0.30", "11.02", "1.102"], ["0.40", "12.70", "1.270"],
        ]
        self.assertEqual(_wide_time_to_series(pendulum)[1], [])

    def test_columns_that_name_periods_still_become_a_series(self):
        for headers in (["2023", "2024"], ["Jan", "Feb"], ["Q1 2025", "Q2 2025"], ["Week 1", "Week 2"]):
            with self.subTest(headers=headers):
                rows = [["site", *headers], ["north", "3", "4"], ["south", "5", "6"]]
                self.assertEqual(_wide_time_to_series(rows)[1], ["wide_to_long"])

    def test_a_row_label_is_not_read_as_inches(self):
        entry = {
            "kind": "table", "request_id": "g_table", "evidence_id": "E_D_g_table", "dataset": None,
            "table": {"headers": ["length_m", "g"], "rows": [["0.30", "9.75"]], "units": ["m", ""]},
        }
        text = _formula_input(
            "g", {"table": "g_table", "column": "g", "row": "0.30"}, {"g_table": entry}, ["g_table"], []
        )["en"]
        self.assertIn("0.30", text)
        self.assertNotIn(("0.30", "in"), _extract_numbers_with_unit(text))

    def test_formula_asterisks_are_kept_and_emphasis_still_works(self):
        self.assertEqual(_escape_times_signs("T = 2*pi*sqrt(L/g)"), r"T = 2\*pi\*sqrt(L/g)")
        for text in ("a **bold** word and *one* more", "`2*pi*r`", "$2*x*y$", "```\na*b*c\n```", "粗**體**字"):
            with self.subTest(text=text):
                self.assertEqual(_escape_times_signs(text), text)


if __name__ == "__main__":
    unittest.main()
