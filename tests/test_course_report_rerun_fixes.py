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


if __name__ == "__main__":
    unittest.main()
