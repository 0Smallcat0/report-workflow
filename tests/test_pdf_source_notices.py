import unittest
import sys
import types
from unittest.mock import patch

from report_workflow.nodes.source_parse import run_source_parse
from report_workflow.state import ReportState
from report_workflow.parsers.semi_structured_parser import parse_pdf


class PdfSourceNoticeTests(unittest.TestCase):
    def test_parser_reports_image_and_completely_text_free_pages(self):
        class Page:
            def __init__(self, text, images):
                self.text, self.images = text, images
            def extract_text(self):
                return self.text
            def extract_tables(self):
                return []
        class Pdf:
            pages = [Page("Readable text", []), Page("", [{}]), Page("23", [{}])]
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
        with patch.dict(sys.modules, {"pdfplumber": types.SimpleNamespace(open=lambda path: Pdf())}):
            result = parse_pdf("slides.pdf")
        self.assertEqual(result["no_text_pages"], [2])
        self.assertEqual(result["image_pages"], [2, 3])

    def test_selected_pdf_pages_surface_text_and_table_notices(self):
        state = ReportState(job_id="notice", sources={"source_registry": [{
            "file_name": "slides.pdf", "file_type": "pdf", "file_path": "slides.pdf",
            "selection": {"pages": [(2, 4)]},
        }]})
        parsed = {"success": True, "blocks": [{"block_id": "p2", "block_type": "paragraph",
                    "page_number": 2, "content": "Readable page text"}],
                  "no_text_pages": [1, 3], "image_pages": [3, 5]}
        with patch("report_workflow.nodes.source_parse.parse_single_source", return_value=parsed), \
             patch("report_workflow.nodes.source_parse.write_json_artifact", return_value="registry.json"):
            run_source_parse(state)
        notices = "\n".join(state.runtime["warnings"])
        self.assertIn("pages 3 have no text layer", notices)
        self.assertIn("pages 3 contain images", notices)
        self.assertNotIn("pages 5", notices)


if __name__ == "__main__":
    unittest.main()
