import tempfile
import unittest
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from report_workflow.nodes.post_render_validate import _layout_warnings


class RenderWarningTests(unittest.TestCase):
    def test_duplicate_number_toc_and_missing_font_are_advisory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'a.docx'
            doc = Document()
            doc.add_heading('1. 1. Introduction', 1)
            doc.add_heading('1. Background', 1)
            paragraph = doc.add_paragraph()
            instruction = OxmlElement('w:instrText')
            instruction.text = ' TOC \\o "1-3" '
            paragraph._p.append(instruction)
            doc.save(path)
            warnings = _layout_warnings(Document(path), str(path), {'toc': True, 'cjk_font': 'RequestedFont'})
            self.assertTrue(any('duplicated numbering' in w for w in warnings), warnings)
            self.assertTrue(any('duplicate heading number' in w for w in warnings), warnings)
            self.assertTrue(any('no cached entries' in w for w in warnings), warnings)
            self.assertTrue(any('RequestedFont' in w and 'absent' in w for w in warnings), warnings)
            no_toc_warnings = _layout_warnings(Document(path), str(path), {'toc': False})
            self.assertFalse(any('contents' in w for w in no_toc_warnings))
