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
    sys.path.insert(0, str(PACKAGE))
    try:
        spec = importlib.util.spec_from_file_location("web_check", ROOT / "docs" / "check" / "web_check.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(PACKAGE))
        for name in ("reference_list", "reference_match"):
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


class PageTest(unittest.TestCase):
    def test_the_page_may_only_reach_the_registries_it_names(self):
        html = (ROOT / "docs" / "check" / "index.html").read_text(encoding="utf-8")
        allowed = re.search(r"connect-src ([^;]+)", html).group(1).split()
        self.assertEqual(allowed, [
            "'self'", "https://cdn.jsdelivr.net/pyodide/", "https://doi.org", "https://api.crossref.org",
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
            for name in ("index.html", "app.js", "style.css", "web_check.py"):
                self.assertTrue((page / name).is_file())


if __name__ == "__main__":
    unittest.main()
