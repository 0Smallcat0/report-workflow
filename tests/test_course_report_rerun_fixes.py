"""Defects found writing two Chinese course reports with the tool (2026-11-28).

37-23 (a course reflection built from slides and a lecture transcript) and
37-05 (a four-section project report) each needed hand post-processing after
publish. Every test here is one of those manual steps or false verdicts.
"""
import unittest

from report_workflow.nodes.citation_bind import resolve_citations_publication

_DECLARED_ROW = {
    "evidence_id": "E1",
    "source_id": "S1",
    "content": "毒物替代測試",
    "source_role": "research_document",
    "source_file_name": "slides.pdf",
    "citation": {"author": "王應然", "year": "2026", "title": "毒物替代測試"},
}


class NoReferencesAlsoDropsInTextCitations(unittest.TestCase):
    """`references: false` used to drop only the list.

    37-23 then shipped 65 「（王應然，2026）」 pointing at a reference list the
    document no longer had, and a script deleted them by hand after publish.
    """

    def test_in_text_author_year_is_kept_by_default(self):
        resolved, *_ = resolve_citations_publication(
            "替代方法正在被法規接受 [CITE:E1]。\n", [dict(_DECLARED_ROW)], []
        )
        self.assertIn("（王應然，2026）", resolved)

    def test_no_references_leaves_no_in_text_citation(self):
        resolved, audit, *_ = resolve_citations_publication(
            "替代方法正在被法規接受 [CITE:E1]。\n",
            [dict(_DECLARED_ROW)],
            [],
            in_text_citations=False,
        )
        self.assertEqual(resolved.strip(), "替代方法正在被法規接受。")
        # The trace is still kept: the claim is still bound to its evidence.
        self.assertTrue(all(entry["resolved"] for entry in audit))


class SpaceAfterUrlSurvivesCitationCleanup(unittest.TestCase):
    """37-05: 「https://github.com/x/fourbar ，」 lost its space.

    The space is the author's: it ends the link before the full-width comma.
    The cleanup that removes a space a vanished citation leaves before 。 also
    took this one, and the delivered text differed from the reviewed source.
    """

    _ROW = {
        "evidence_id": "E2",
        "source_id": "S2",
        "content": "release v1.1.2",
        "source_role": "internal_project_source",
        "source_file_name": "release.md",
    }

    def test_space_between_url_and_fullwidth_comma_is_kept(self):
        draft = "原始碼公開在 https://github.com/x/fourbar ，程式包在 https://github.com/x/fourbar/releases [CITE:E2]。\n"
        resolved, *_ = resolve_citations_publication(draft, [dict(self._ROW)], [])
        self.assertIn("https://github.com/x/fourbar ，", resolved)
        self.assertIn("https://github.com/x/fourbar/releases 。", resolved)

    def test_space_left_by_a_vanished_citation_is_still_removed(self):
        resolved, *_ = resolve_citations_publication("價格週期支配 [CITE:E2]。\n", [dict(self._ROW)], [])
        self.assertEqual(resolved.strip(), "價格週期支配。")


class EarlyLaterStageFilesSayHowToProceed(unittest.TestCase):
    """37-05: claim_matrix, outline and drafts written at once were refused.

    Refusing them is deliberate (the stage that validates them has not been
    reached), but the message said to delete each file "if you created it" —
    the author's own outline and drafts — and never that they only had to be
    set aside until their stage came up. The author found that out by trial.
    """

    def _message(self):
        from report_workflow.automation_harness import _scope_violation_message

        return _scope_violation_message("claim_matrix", [
            {"relative_path": "outline.json", "reason": "changed outside current stage write scope"},
            {"relative_path": "structured_drafts.json", "reason": "changed outside current stage write scope"},
        ])

    def test_names_the_stage_each_early_file_belongs_to(self):
        message = self._message()
        self.assertIn("outline.json (owned by the later outline stage)", message)
        self.assertIn("structured_drafts.json (owned by the later drafts stage)", message)

    def test_says_to_set_them_aside_not_delete_them(self):
        message = self._message()
        self.assertIn("move it out of the run directory (keep it)", message)
        self.assertIn("get_next_action", message)


class SecondStartReportNamesTheFirstRun(unittest.TestCase):
    """37-23: calling start_report twice opened run_4ff697a4 beside run_58d03d50.

    Nothing said so; the author found the stray folder later. A second run can
    be intended, so it is not refused — but the response names the earlier one.
    """

    def _start(self, src, out):
        from unittest.mock import patch

        from report_workflow.agent_wrapper import start_report_task

        with patch("report_workflow.preflight.importlib.util.find_spec", return_value=object()), \
             patch("report_workflow.preflight._find_executable", return_value="/usr/bin/tool"):
            return start_report_task(
                "課堂報告",
                [str(src)],
                output_dir=str(out),
                report_profile="custom",
                title="同一份報告",
                preflight_confirmed=True,
                preflight_decisions={
                    "confirmed_by_user": True,
                    "install_decisions": {},
                    "feature_decisions": {"web_research": "skip", "notebook_sync": "skip"},
                },
            )

    def test_second_call_warns_with_the_first_job_id(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "notes.md"
            src.write_text("# 筆記\n\n替代方法要經過驗證才會被法規接受。\n", encoding="utf-8")
            out = Path(tmpdir) / "out"
            first = self._start(src, out)
            self.assertEqual(first["status"], "awaiting_agent_artifacts", first)
            self.assertFalse(
                any("already" in w for w in first.get("warnings", [])), first.get("warnings")
            )
            second = self._start(src, out)
            self.assertEqual(second["status"], "awaiting_agent_artifacts", second)
            self.assertNotEqual(first["job_id"], second["job_id"])
            joined = " ".join(second.get("warnings", []))
            self.assertIn(first["job_id"], joined)
            self.assertIn(first["job_id"], second["message"])


if __name__ == "__main__":
    unittest.main()
