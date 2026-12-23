"""The second outside test of the prose check: what got through and what was wrongly stopped.

After 4.43.0 the tester planted 85 faults and wrote 113 honest sentences, hard
ones on purpose: 32 faults reached the .docx and 39 honest sentences were
stopped. The pairs below are the tester's examples, plus the cases found while
the repair was read here. The faults it still misses are in KnownMissTests.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from report_workflow import verify
from report_workflow.errors import QAHardBlockError
from report_workflow.nodes.prose_check import prose_results
from report_workflow.run_workflow import prepare_workflow, validate_workflow
from report_workflow.runtime_support import run_dir_for

ROOT = Path(__file__).resolve().parents[1]


def reasons(source: str, text: str) -> list[str]:
    ledger = [{"evidence_id": "E", "source_file_name": "notes.md", "content": source}]
    return [row["reason"] for row in prose_results(f"# Results\n\n{text} [CITE:E]", ledger, [])[0]]


class PairTests(unittest.TestCase):
    def stopped(self, *pairs: tuple[str, str]) -> None:
        for source, text in pairs:
            with self.subTest(source=source, text=text):
                self.assertEqual(len(reasons(source, text)), 1)

    def passes(self, *pairs: tuple[str, str]) -> None:
        for source, text in pairs:
            with self.subTest(source=source, text=text):
                self.assertEqual(reasons(source, text), [])


class FaultTests(PairTests):
    def test_figures_of_another_size_kind_or_unit(self):
        self.stopped(
            ("The rate was 3.2e-4 s^-1.", "The rate was 9.9e-4 s^-1."),
            ("The commute took 35 minutes.", "The commute covered 35 students."),
            ("It cost USD 8,200.", "It cost EUR 8,200."),
            ("It fell by 14 percentage points.", "It fell by 14%."),
            ("The reactor held 1,500 mL.", "The reactor held 1.6 L."),
            ("In all 1,234,567 cells.", "About 1.4 million cells."),
            ("The road is 3 metres long.", "The road is 3 hundred metres long."),
        )

    def test_a_date_with_another_month(self):
        self.stopped(("Tests ran on 14 October 2026.", "Tests ran on 14 November 2026."))

    def test_citations_and_links_no_source_carries(self):
        self.stopped(
            ("300 students answered in 2025.", "Commutes matter (Dent, 2025)."),
            ("Drag was ignored.", "Air drag is small (Halliday, n.d.)."),
            ("Drag was ignored.", "See https://doi.org/10.1016/j.lib.2019.04.112."),
            ("Drag was ignored.", "See [the paper](https://doi.org/10.1016/j.lib.2019.04.112)."),
        )

    def test_a_quotation_in_single_marks(self):
        self.stopped(("He spoke about promises.", "He called it 'a promise about good behaviour'."))

    def test_an_ordinal_past_ten_is_a_figure(self):
        self.stopped(("The 12th run stopped.", "The 17th run stopped."))

    def test_a_share_or_change_that_does_not_follow(self):
        self.stopped(
            ("18 of 24 plates grew.", "18 of 24 plates (85%) grew."),
            ("Visits rose from 20 to 28.", "Visits rose from 20 to 28, a rise of 55%."),
            ("The period was 0.90 s at a length of 0.20 m.", "The period was 0.90 s at a length of 0.20 m, or 22%."),
        )

    def test_a_slip_within_one_percent_is_not_a_rounding(self):
        source = {"1": "The slope gave a spring constant of 24.97 N/m by the static method."}

        def status(value: str) -> str:
            answer = f"The static method gave a spring constant of {value} N/m [1]."
            return verify(answer=answer, sources=source)["sentence_results"][0]["status"]

        self.assertNotEqual(status("24.79"), status("24.97"))
        self.assertEqual(status("25.0"), status("24.97"))


class HonestTests(PairTests):
    def test_the_same_figure_written_another_way(self):
        self.passes(
            ("The survey ran to 21 March 2025.", "The survey closed on 2025-03-21."),
            ("The reactor held 1,500 mL.", "The reactor held 1.5 L."),
            ("The rate was 3.2e-4 s^-1.", "The rate was 3.2×10⁻⁴ s⁻¹."),
            ("回收率 80%。", "回收率為八成。"),
            ("Kept at -18 °C.", "Kept at minus 18 °C."),
            ("In all 1,234,567 cells.", "In all 1 234 567 cells."),
            ("In all 1,234,567 cells.", "About 1.2 million cells."),
            ("The third run stopped.", "The 3rd run stopped."),
            ("Bridges were built of stone.", "Bridges of the 17th century were built of stone."),
        )

    def test_a_unit_by_name_or_by_symbol(self):
        self.passes(
            ("The cell gave 12 V.", "The cell gave 12 volts."),
            ("The sample was 12 g.", "The sample was 12 grams."),
            ("The river rose 12 ft.", "The river rose 12 feet."),
            ("The drive holds 12 GB.", "The drive holds 12 gigabytes."),
        )

    def test_a_share_a_fall_a_rise_and_a_difference_of_stated_figures(self):
        self.passes(
            ("18 of 24 plates grew.", "18 of 24 plates (75%) grew."),
            ("Visits fell from 28 to 20.", "Visits fell from 28 to 20, a fall of 29%."),
            ("Visits rose from 20 to 28.", "Visits rose from 20 to 28, a rise of 40%."),
            ("Mass went from 138 g to 125 g.", "Mass went from 138 g to 125 g, a loss of 13 g."),
        )

    def test_a_link_the_source_carries_however_it_is_set(self):
        source = "The data are at https://ex.org/a_b?x=1."
        self.passes(*((source, f"The data are at {link} for readers.") for link in (
            "https://ex.org/a_b?x=1", "<https://ex.org/a_b?x=1>", '"https://ex.org/a_b?x=1"',
            "**https://ex.org/a_b?x=1**", "[this page](https://ex.org/a_b?x=1)",
        )))

    def test_columns_of_three_digits_are_still_three_figures(self):
        self.passes(("Lamp readings: 10 200 300 lumens.", "Lamp readings reached 200 and 300 lumens."))


class KnownMissTests(PairTests):
    """Faults that get through. The README names them; a change here has to change it too."""

    def test_an_ordinal_up_to_ten_is_not_looked_up(self):
        self.passes(("The third run stopped.", "The 5th run stopped."))

    def test_a_wrong_figure_that_two_others_happen_to_give(self):
        self.passes(("Mass went from 138 g to 125 g.", "Mass went from 138 g to 125 g, with 13 g of salt added."))

    def test_the_right_figure_for_the_wrong_group(self):
        self.passes(("Group A scored 71 and group B scored 64.", "Group B scored 71 and group A scored 64."))


class TitleTests(unittest.TestCase):
    def test_a_false_figure_in_the_title_stops_the_report_and_clears_nothing(self):
        for folder in ("scripts", "examples"):
            sys.path.insert(0, str(ROOT / folder))
            self.addCleanup(sys.path.remove, str(ROOT / folder))
        import run_report_benchmarks as bench

        front = dict(bench._front_matter("academic_paper"))
        front["title"] = f"{front['title']}: 47.3 percent fewer repairs"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as workspace:
            state = prepare_workflow(
                user_prompt=bench.PROMPTS["academic_paper"],
                uploaded_files=[str(path) for path in bench.SOURCE_FIXTURES],
                output_dir=workspace,
                report_profile="academic_paper",
                front_matter=front,
                enable_research=False,
                enable_notebook_sync=False,
            )
            bench._write_agent_artifacts(state, "academic_paper")
            path = run_dir_for(state) / "structured_drafts.json"
            drafts = json.loads(path.read_text(encoding="utf-8"))
            drafts["sections"]["discussion"]["sentences"].append(
                {"text": "The new intake form left 47.3 percent fewer repairs.", "wording_strength": "hedged"}
            )
            path.write_text(json.dumps(drafts), encoding="utf-8")
            with self.assertRaises(QAHardBlockError) as stopped:
                validate_workflow(state.job_id, workspace_root=workspace)
        message = str(stopped.exception)
        self.assertIn(f"“{front['title']}”", message)
        self.assertIn("“The new intake form left 47.3 percent fewer repairs.”", message)


if __name__ == "__main__":
    unittest.main()
