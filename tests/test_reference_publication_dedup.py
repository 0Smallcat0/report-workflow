"""One publication may be supplied in several source files (37-26)."""
import unittest

from report_workflow.nodes.citation_bind import _build_bibtex, _dedupe_cited_sources, resolve_citations_publication


class PublicationDedupTests(unittest.TestCase):
    def setUp(self):
        base = {"author": "經濟部能源署", "year": "2026", "title": "電力供需報告"}
        self.rows = [
            {"evidence_id": "E1", "source_id": "pdf", "source_file_name": "report.pdf", "file_type": "pdf", "source_role": "primary_source", "citation": base},
            {"evidence_id": "E2", "source_id": "csv", "source_file_name": "table.csv", "file_type": "csv", "source_role": "primary_source", "citation": {**base, "url": "https://example.org/report"}},
            {"evidence_id": "E3", "source_id": "mirror", "source_file_name": "mirror.pdf", "file_type": "pdf", "source_role": "primary_source", "citation": {"author": "Other", "title": "Other title", "url": "http://www.example.org/report/"}},
            {"evidence_id": "E4", "source_id": "other", "source_file_name": "other.pdf", "file_type": "pdf", "source_role": "primary_source", "citation": {**base, "title": "另一份報告"}},
        ]

    def test_apa_merges_same_publication_but_preserves_other_work(self):
        text, _, refs, _, _ = resolve_citations_publication("[CITE:E1] [CITE:E2] [CITE:E3] [CITE:E4]", self.rows, [])
        self.assertEqual(len(refs), 2)
        self.assertIn("example.org/report", refs[0])
        self.assertIn("經濟部能源署", text)
        self.assertEqual(_build_bibtex(self.rows, []).count("@misc"), 2)

    def test_numeric_citations_share_a_number_across_files(self):
        text, _, refs, _, _ = resolve_citations_publication("[CITE:E1] / [CITE:E2] / [CITE:E3] / [CITE:E4]", self.rows, [], citation_style="gb_t_7714_2015")
        self.assertEqual(text, "[1] / [1] / [1] / [2]")
        self.assertEqual(len(refs), 2)

    def test_table_qualifier_matches_report_but_not_a_different_year(self):
        excerpt = {**self.rows[1], "citation": {**self.rows[0]["citation"], "title": "電力供需報告（新增燃氣機組規劃）"}}
        different_year = {**excerpt, "source_id": "older", "evidence_id": "E5", "citation": {**excerpt["citation"], "year": "2025"}}
        text, _, refs, _, _ = resolve_citations_publication("[CITE:E1] / [CITE:E2] / [CITE:E5]", [self.rows[0], excerpt, different_year], [], citation_style="gb_t_7714_2015")
        self.assertEqual(text, "[1] / [1] / [2]")
        self.assertEqual(len(refs), 2)

    def test_extracted_news_table_matches_reported_article(self):
        article = {**self.rows[0], "citation": {"author": "新頭殼", "year": "2025", "title": "興達電廠燃氣複循環機組新建工程報導"}}
        table = {**self.rows[1], "citation": {"author": "新頭殼", "year": "2025", "title": "興達電廠燃氣複循環機組新建工程（總經費、裝置容量、年發電量）"}}
        _, _, refs, _, _ = resolve_citations_publication("[CITE:E2] [CITE:E1]", [table, article], [])
        self.assertEqual(len(refs), 1)
        self.assertIn("工程報導", refs[0])

    def test_extracted_link_matching_a_cited_publication_is_not_added_twice(self):
        extracted = [{"url": "http://www.example.org/report/"}, {"url": "https://other.example/path"}]
        audit = [{"cite_id": "E1", "resolved": True}]
        self.assertEqual(_dedupe_cited_sources(extracted, self.rows, audit), extracted[1:])
        self.assertEqual(_dedupe_cited_sources(extracted, self.rows, []), extracted)

    def test_url_path_and_query_case_distinguish_publications(self):
        rows = []
        for index, url in enumerate(("https://EXAMPLE.org/Report?edition=A", "https://example.org/report?edition=A", "https://example.org/Report?edition=a"), 1):
            rows.append({"evidence_id": f"E{index}", "source_id": f"S{index}", "source_file_name": f"{index}.pdf", "file_type": "pdf", "source_role": "primary_source", "citation": {"author": f"Author {index}", "title": f"Work {index}", "url": url}})
        _, _, refs, _, _ = resolve_citations_publication("[CITE:E1] [CITE:E2] [CITE:E3]", rows, [])
        self.assertEqual(len(refs), 3)
        extracted = [{"url": row["citation"]["url"]} for row in rows]
        self.assertEqual(_dedupe_cited_sources(extracted, rows, [{"cite_id": "E1", "resolved": True}]), extracted[1:])

