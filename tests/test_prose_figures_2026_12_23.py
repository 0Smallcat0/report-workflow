"""A wrong figure, an uncited one or an invented citation in the prose stops the report.

An outside tester planted six faults in honest reports made with 4.42.0
(2026-12-23). Five of the six were delivered in the .docx with every gate
green, because the gates read the claim list and the fault was only in the
prose. The README had promised the opposite. The six are the tests below, once
one by one against the checker and once through the whole pipeline; the honest
sentences the same check used to stop while it was being tuned are here too.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from docx import Document

from report_workflow.errors import QAHardBlockError
from report_workflow.nodes.prose_check import prose_results
from report_workflow.run_workflow import prepare_workflow, render_workflow, validate_workflow
from report_workflow.runtime_support import run_dir_for

ROOT = Path(__file__).resolve().parents[1]


def _row(evidence_id: str, content: str, name: str = "notes.md", **extra) -> dict:
    return {"evidence_id": evidence_id, "source_file_name": name, "content": content, **extra}


LEDGER = [
    _row("E_study", "Median study time was 8.4 hours per week for the 180 students who answered the survey."),
    _row("E_fail", "34% of the students said that opening hours were too short.", "survey.csv"),
    _row(
        "E_g",
        "",
        "pendulum.csv",
        table_grid={
            "headers": ["length_m", "period_s", "g (m/s^2)", "trials"],
            "rows": [["0.20", "0.901", "9.72", "10"], ["0.80", "1.801", "9.74", "10"]],
        },
    ),
    _row("E_lit", "Libraries that stay open late see more visits.", "lee.pdf",
         citation={"author": "Lee, J., & Rae, W.", "year": 2021, "title": "Night use of the campus library"}),
    _row("E_cost", "台灣 2025 年發電量為 2,900 億度，其中天然氣占 47.8%。", "energy.md"),
]
CLAIMS = [{
    "claim_id": "c1", "status": "supported", "evidence_ids": ["E_study"],
    "claim_text": "Median study time was 8.4 hours per week.",
}]


def check(text: str, *, figure_plan: dict | None = None, extra: dict | None = None) -> list[str]:
    return [result["reason"] for result in prose_results(text, LEDGER, CLAIMS, figure_plan, extra)[0]]


class PlantedFaultTests(unittest.TestCase):
    def blocked(self, text: str, *needles: str, **kwargs) -> None:
        reasons = check(text, **kwargs)
        self.assertEqual(len(reasons), 1, reasons)
        for needle in needles:
            self.assertIn(needle, reasons[0])

    def test_p1_cited_sentence_with_another_figure(self):
        self.blocked("Median study time was 9.4 hours per week [CITE:E_study].", "9.4", "8.4")

    def test_p2_uncited_figure(self):
        self.blocked("In the same survey, 45% of these students failed at least one course.", "45%")

    def test_p3_invented_citation(self):
        for text in (
            "Late opening raises attendance (Smith, 2019).",
            "Smith (2019) found that late opening raises attendance.",
            "Smith and Lee (2019) found that late opening raises attendance.",
            "Late opening raises attendance (Lee & Rae, 2021; Smith et al., 2019).",
            "延長開館會增加到館人次（王小明，2019）。",
        ):
            with self.subTest(text=text):
                self.blocked(text, "2019", "no source names")

    def test_p4_abstract_disagrees_with_the_source(self):
        self.blocked(
            "# Abstract\n\nMedian study time was 12.6 hours per week.\n\n"
            "# Results\n\nMedian study time was 8.4 hours per week [CITE:E_study].",
            "12.6",
        )

    def test_p5_table_caption(self):
        self.blocked(
            "[TABLE:E_g Pendulum results, g = 12.47 m/s^2, 3.6 percent error, 25 trials]",
            "12.47", "3.6", "25",
        )

    def test_spelled_out_figures_headings_and_hand_written_tables(self):
        self.blocked("About forty-five percent of these students failed.", "45")
        self.blocked("# Study time rose to 9.4 hours\n\nThe survey explains why.", "9.4")
        self.blocked("| group | hours |\n| --- | --- |\n| students | 9.4 |", "9.4")

    def test_figure_title(self):
        self.blocked(
            "The chart shows study time.", "9.4",
            figure_plan={"figures": [{"figure_id": "1", "title": "Study time, median 9.4 hours",
                                      "source_evidence_ids": ["E_study"]}]},
        )

    def test_reworded_quotation(self):
        self.blocked('One report says "libraries that close early see fewer visits" [CITE:E_lit].', "word for word")

    def test_a_date_is_named_as_a_date(self):
        self.blocked("11/6 的課談到發電量。", "the date 11/6 is in no source")

    def test_message_names_the_evidence_that_holds_the_figure(self):
        self.blocked("Bicycles scored 8.4 on the index.", "E_study states it beside other words")


class HonestProseTests(unittest.TestCase):
    def passes(self, text: str, **kwargs) -> None:
        self.assertEqual(check(text, **kwargs), [])

    def test_figures_the_sources_state(self):
        self.passes("Median study time was 8.4 hours per week [CITE:E_study].")
        self.passes("Median study time was 8.4 hours per week.")
        self.passes("The period rose from 0.901 s to 1.801 s as the length grew to 0.80 m [CITE:E_g].")
        self.passes("[TABLE:E_g Pendulum results, 10 trials at each length]")
        self.passes("天然氣占 2025 年發電量的 47.8% [CITE:E_cost]。")

    def test_ordinary_small_numbers_are_not_figures(self):
        for text in (
            "Two things limit how far this travels.",
            "The report has 3 sections and answers 2 questions.",
            "台灣離日本還有一倍的距離，占比應維持近三年的速度。",
            "(1) Record the survey. (2) Compare the answers.",
            "1. Record the survey.\n2. Compare the answers.",
            "## 2.1 Study time\n\nSee Table 3 and Section 4.2.",
        ):
            with self.subTest(text=text):
                self.passes(text)

    def test_names_and_conventions_are_not_figures(self):
        self.passes("The 95% confidence interval was not computed.")
        self.passes("A Python 3.12 script and a 5-point scale were used, as ISO 9001 asks.")
        self.passes("第3組負責量測。")

    def test_two_honest_sentences_of_the_drone_market_report(self):
        self.passes("以全部掛牌為分母時，前三名只佔兩成上下。")
        self.passes("這也表示「哪一段真的走量」這個問題，這份資料回答不了。")
        self.assertEqual(len(check("前三名佔兩成五。")), 1)
        self.assertEqual(len(check("評論寫道「延長開館沒有任何用處」。")), 1)

    def test_the_counted_noun_may_differ_but_not_the_unit(self):
        self.passes("The 180 respondents gave their study time [CITE:E_study].")
        self.assertEqual(len(check("They studied 180 hours [CITE:E_study].")), 1)

    def test_formula_constants_are_not_figures(self):
        self.passes("The period follows T = 2*pi*sqrt(L/g), so g = 4*pi^2*L/T^2.")
        self.passes("The period follows $T = 2\\pi\\sqrt{L/g}$.")

    def test_a_value_given_by_a_formula_is_a_figure(self):
        self.assertEqual(len(check("Gravity came out as $g = 12.47\\ \\text{m/s}^2$ [CITE:E_g].")), 1)

    def test_citation_the_sources_carry(self):
        self.passes("Late opening raises attendance (Lee & Rae, 2021).")
        self.passes("Lee and Rae (2021) report more visits.")
        self.passes("The survey ran in spring (March 2021 is when Lee wrote).", extra={"request": "survey of March 2021"})

    def test_figures_from_the_request(self):
        self.passes("The council set a budget of USD 12,500.", extra={"the request": "the council budget is USD 12,500"})

    def test_a_reference_list_is_not_prose(self):
        self.passes("# References\n\nSmith, A. (2019). Another paper. Journal, 12(3), 45-67.")


class WholePipelineTests(unittest.TestCase):
    """The same faults in a report that is otherwise complete."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "scripts"))
        sys.path.insert(0, str(ROOT / "examples"))
        import run_report_benchmarks
        import source_to_report

        cls.benchmark, cls.example = run_report_benchmarks, source_to_report

    @classmethod
    def tearDownClass(cls):
        for folder in ("scripts", "examples"):
            sys.path.remove(str(ROOT / folder))

    def prepared(self, workspace: str):
        bench = self.benchmark
        state = prepare_workflow(
            user_prompt=bench.PROMPTS["academic_paper"],
            uploaded_files=[str(path) for path in bench.SOURCE_FIXTURES],
            output_dir=workspace,
            report_profile="academic_paper",
            front_matter=bench._front_matter("academic_paper"),
            enable_research=False,
            enable_notebook_sync=False,
        )
        bench._write_agent_artifacts(state, "academic_paper")
        return state, run_dir_for(state)

    def test_five_faults_in_the_prose_stop_the_report(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as workspace:
            state, run_dir = self.prepared(workspace)
            path = run_dir / "structured_drafts.json"
            drafts = json.loads(path.read_text(encoding="utf-8"))
            sections = drafts["sections"]

            def add(section_id: str, text: str, **ids) -> None:
                sections[section_id]["sentences"].append({"text": text, "wording_strength": "hedged", **ids})

            measured = next(
                sentence for section in sections.values() for sentence in section["sentences"]
                if "c_measurement" in sentence.get("claim_ids", [])
            )
            cited = {key: measured[key] for key in ("evidence_ids", "citation_ids")}
            grid = next(
                row["evidence_id"]
                for row in map(json.loads, (run_dir / "evidence_ledger.jsonl").read_text(encoding="utf-8").splitlines())
                if isinstance(row.get("table_grid"), dict)
            )
            add("discussion", "The structured workflow left an error rate of 5.3 percent in the notes.", **cited)
            add("discussion", "In the same pilot, 45% of the participants gave up on the survey.")
            add("discussion", "Structured intake is known to lower repair work (Smith, 2019).")
            add("results", f"[TABLE:{grid} Pilot results over 96 participants]")
            abstract = sections["abstract"]["sentences"][0]
            self.assertIn("28 to 20 minutes", abstract["text"])
            abstract["text"] = abstract["text"].replace("28 to 20 minutes", "28 to 13 minutes")
            path.write_text(json.dumps(drafts), encoding="utf-8")

            with self.assertRaises(QAHardBlockError) as stopped:
                validate_workflow(state.job_id, workspace_root=workspace)
            message = str(stopped.exception)
            for needle in ("5.3", "45%", "(Smith, 2019)", "96", "13 minutes", "[FU]"):
                self.assertIn(needle, message)
            with self.assertRaises(QAHardBlockError):
                render_workflow(state.job_id, workspace_root=workspace)
            self.assertFalse((run_dir / "published" / "report.docx").exists())

    def test_sixth_fault_a_chart_point_the_data_does_not_have(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as workspace:
            state, run_dir = self.prepared(workspace)
            path = run_dir / "section_drafts" / "figure_plan.json"
            text = path.read_text(encoding="utf-8")
            plan = json.loads(text)
            line = next(figure for figure in plan["figures"] if figure.get("figure_type") == "line")

            def bump(node):
                if isinstance(node, dict):
                    return {key: bump(value) for key, value in node.items()}
                if isinstance(node, list):
                    return [bump(value) for value in node]
                return 63 if node in (31, 31.0, "31") else node

            line["data"] = bump(line["data"])
            self.assertNotEqual(json.loads(text), plan)
            path.write_text(json.dumps(plan), encoding="utf-8")
            with self.assertRaises(QAHardBlockError) as stopped:
                validate_workflow(state.job_id, workspace_root=workspace)
            self.assertIn("63", str(stopped.exception))

    def test_honest_reports_are_delivered(self):
        # The third honest report, a lab report with formulas, is below.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as workspace:
            state, run_dir = self.prepared(workspace)
            validate_workflow(state.job_id, workspace_root=workspace)
            report = json.loads((run_dir / "factuality_report.json").read_text(encoding="utf-8"))
            self.assertIn("FU", report["checkers_run"])
            self.assertGreater(report["prose_check"]["figures_checked"], 10)
            self.assertEqual(report["blocked_count"], 0)

            example = self.example
            state = prepare_workflow(
                user_prompt=example.PROMPT,
                uploaded_files=[str(path) for path in example.SOURCES],
                output_dir=workspace,
                report_profile=example.PROFILE,
                enable_research=False,
                enable_notebook_sync=False,
            )
            example.author(state)
            validate_workflow(state.job_id, workspace_root=workspace)
            rendered = render_workflow(state.job_id, workspace_root=workspace)
            self.assertTrue((Path(rendered.output["published_dir"]) / "report.docx").exists())

    def test_honest_lab_report_keeps_its_formula(self):
        bench = self.benchmark
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as workspace:
            state = prepare_workflow(
                user_prompt=bench.PROMPTS["engineering_lab_report"],
                uploaded_files=[str(path) for path in bench.SOURCE_FIXTURES],
                output_dir=workspace,
                report_profile="engineering_lab_report",
                front_matter=bench._front_matter("engineering_lab_report"),
                enable_research=False,
                enable_notebook_sync=False,
            )
            bench._write_agent_artifacts(state, "engineering_lab_report")
            path = run_dir_for(state) / "structured_drafts.json"
            drafts = json.loads(path.read_text(encoding="utf-8"))
            section = next(s for s in drafts["sections"].values() if s["sentences"])
            section["sentences"].append({
                "text": "A pendulum of length L has the period T = 2*pi*sqrt(L/g).", "wording_strength": "hedged",
            })
            path.write_text(json.dumps(drafts), encoding="utf-8")
            validate_workflow(state.job_id, workspace_root=workspace)
            rendered = render_workflow(state.job_id, workspace_root=workspace)
            document = Document(str(Path(rendered.output["published_dir"]) / "report.docx"))
            text = "\n".join(paragraph.text for paragraph in document.paragraphs)
            self.assertIn("T = 2*pi*sqrt(L/g)", text)


if __name__ == "__main__":
    unittest.main()
