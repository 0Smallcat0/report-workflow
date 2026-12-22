"""The reference-checking web page: what its Python does with a browser's answers.

``docs/check/web_check.py`` runs under Pyodide beside flat copies of
``reference_list`` and ``reference_match``; here it runs in CPython against
the same two files, with the answers a browser would bring.
"""
import importlib.util
import json
import re
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "report_workflow"

DATACITE = {
    "data": {"attributes": {
        "titles": [{"title": "QLoRA: Efficient Finetuning of Quantized LLMs"}],
        "creators": [{"name": "Dettmers, Tim", "givenName": "Tim", "familyName": "Dettmers"},
                     {"name": "Pagnoni, Artidoro"}],
        "dates": [{"date": "2023-05-23T17:50:33Z", "dateType": "Submitted"}, {"date": "2023", "dateType": "Issued"}],
    }}
}


def load_web_check():
    before = dict(sys.modules)
    sys.path[:0] = [str(PACKAGE), str(ROOT / "docs" / "check")]
    try:
        spec = importlib.util.spec_from_file_location("web_check", ROOT / "docs" / "check" / "web_check.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        del sys.path[:2]
        for name in ("reference_list", "reference_match", "pdf_list"):
            if name not in before:
                sys.modules.pop(name, None)


class WebCheckTest(unittest.TestCase):
    def setUp(self):
        self.web = load_web_check()
        self.asked = []

    def verdict(self, reference, answers):
        self.assertEqual(json.loads(self.web.load("", reference.encode("utf-8"))), [reference])
        for _ in range(10):
            result = json.loads(self.web.step(0))
            if "done" in result:
                return result["done"]
            self.asked.append(result["need"])
            status, body = next((a for part, a in answers.items() if part in result["need"]), (0, ""))
            self.web.answer(result["need"], status, body if isinstance(body, str) else json.dumps(body))
        self.fail(f"never settled: {self.asked}")

    def test_an_arxiv_paper_is_read_from_datacite(self):
        done = self.verdict(
            "Dettmers, T., & Pagnoni, A. (2023). QLoRA: Efficient finetuning of quantized LLMs. arXiv:2305.14314.",
            {"api.datacite.org": (200, DATACITE)},
        )
        self.assertEqual(done["status"], "verified")
        self.assertEqual(done["record"]["authors"], ["Tim Dettmers", "Artidoro Pagnoni"])

    def test_an_arxiv_number_datacite_lacks_does_not_exist_unless_it_is_new(self):
        reference = "Doe, J. (2023). A paper that nobody has ever posted. arXiv:{}.99999."
        self.assertEqual(self.verdict(reference.format("2305"), {"datacite": (404, "{}")})["status"], "not_found")
        now = date.today().strftime("%y%m")
        self.assertEqual(self.verdict(reference.format(now), {"datacite": (404, "{}")})["status"], "unreachable")

    def test_a_doi_whose_metadata_a_page_may_not_read_is_not_called_missing(self):
        reference = "Chen, D. (2021). A study kept by another agency. https://doi.org/10.6120/abc.1"
        done = self.verdict(reference, {"api/handles": (200, "{}")})
        self.assertEqual(done["status"], "needs_review")
        self.web = load_web_check()
        self.assertEqual(self.verdict(reference, {"api/handles": (404, "{}")})["status"], "not_found")
        self.web = load_web_check()
        self.assertEqual(self.verdict(reference, {})["status"], "unreachable")

    def test_half_a_search_is_reported_as_incomplete(self):
        done = self.verdict(
            "Hargrove, M. (2022). Measuring citation drift in undergraduate essays. Journal of Writing, 14, 88.",
            {"crossref": (200, {"message": {"items": [{"title": ["Another work entirely"], "DOI": "10.1/x"}]}}),
             "openalex": (429, "")},
        )
        self.assertTrue(done["incomplete"])
        self.assertNotIn("no Crossref or OpenAlex record", done["message"])

    def test_no_other_site_is_asked(self):
        done = self.verdict(
            "Ministry of Health. (2024). Vaccination schedule for adults. https://www.example.gov/schedule",
            {"crossref": (200, {"message": {"items": []}}), "openalex": (200, {"results": []})},
        )
        self.assertEqual(done["status"], "needs_review")
        self.assertEqual(done["link"], "https://www.example.gov/schedule")
        self.assertFalse([url for url in self.asked if "example.gov" in url.split("?")[0]])


def page(*rows, width=600, gap=14):
    """A PDF page as pdf.js reports it: rows of (x, text), top to bottom."""

    return [width, [[text, x, 700 - i * gap, 5 * len(text), 10] for i, (x, text) in enumerate(rows)]]


class PdfTest(unittest.TestCase):
    def references(self, *pages):
        return json.loads(load_web_check().load_pdf(json.dumps(pages)))

    def test_a_hanging_indent_tells_the_entries_apart(self):
        got = self.references(
            page((50, "The text cites Doe (2020)."), (50, "References"),
                 (50, "Doe, J. (2020). A study of graph-"), (70, "based networks and compu-"),
                 (70, "tation. Journal, 1, 2. https://doi.org/10.1234/"), (70, "abc.5"),
                 (50, "Roe, A. (2021). Another study"), (70, "of things. Journal, 3, 4."), (300, "12")),
            page((70, "Continued on this page."), (50, "Poe, E. (1845). The raven. Evening Mirror."),
                 (50, "Appendix"), (50, "Not a reference (2020).")),
        )
        self.assertEqual(got, [
            "Doe, J. (2020). A study of graph-based networks and computation. Journal, 1, 2. https://doi.org/10.1234/abc.5",
            "Roe, A. (2021). Another study of things. Journal, 3, 4. Continued on this page.",
            "Poe, E. (1845). The raven. Evening Mirror.",
        ])

    def test_numbers_and_columns(self):
        left = page((50, "REFERENCES"), (50, "[1] J. Doe, “A study of"), (65, "networks,” 2020, pp. 3–"), (65, "9."),
                    (50, "[2] A. Roe, “Another"))
        right = page((320, "study of things,” 2021."), (320, "[3] E. Poe, “The raven,” 1845."))
        got = self.references([600, left[1] + right[1]])
        self.assertEqual(got, [
            "J. Doe, “A study of networks,” 2020, pp. 3–9.", "A. Roe, “Another study of things,” 2021.",
            "E. Poe, “The raven,” 1845.",
        ])

    def test_chinese_lines_join_without_a_space(self):
        got = self.references(page(
            (50, "參考文獻"), (50, "王小明（2020）。大學生使用生成式人工智慧撰寫"), (70, "報告之研究。教育學刊，12，1-20。"),
            (50, "李大同（2021）。另一篇研究。教育學刊，13，1-20。"),
        ))
        self.assertEqual(got, [
            "王小明（2020）。大學生使用生成式人工智慧撰寫報告之研究。教育學刊，12，1-20。",
            "李大同（2021）。另一篇研究。教育學刊，13，1-20。",
        ])

    def test_a_pdf_without_a_reference_heading_gives_nothing(self):
        self.assertEqual(self.references(page((50, "A letter from 2020."), (50, "Yours, J."))), [])


class PageTest(unittest.TestCase):
    def test_the_page_may_only_reach_the_registries_it_names(self):
        html = (ROOT / "docs" / "check" / "index.html").read_text(encoding="utf-8")
        allowed = re.search(r"connect-src ([^;]+)", html).group(1).split()
        self.assertEqual(allowed, [
            "'self'", "https://cdn.jsdelivr.net/pyodide/", "https://cdn.jsdelivr.net/npm/pdfjs-dist@4.10.38/",
            "https://doi.org", "https://api.crossref.org",
            "https://data.crosscite.org", "https://api.datacite.org", "https://api.openalex.org",
        ])

    def test_the_built_page_runs_the_package_modules(self):
        spec = importlib.util.spec_from_file_location("build_check_page", ROOT / "scripts" / "build_check_page.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp:
            page = module.build(Path(tmp))
            for name in ("reference_list.py", "reference_match.py"):
                self.assertEqual((page / name).read_bytes(), (PACKAGE / name).read_bytes())
            for name in ("index.html", "app.js", "style.css", "web_check.py", "pdf_list.py"):
                self.assertTrue((page / name).is_file())


if __name__ == "__main__":
    unittest.main()
