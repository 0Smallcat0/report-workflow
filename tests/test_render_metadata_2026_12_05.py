import tempfile
import unittest
import zipfile
from pathlib import Path

from docx import Document

from report_workflow.nodes.docx_render import _apply_document_language, _creator_name, _normalize_doc_properties
from report_workflow.nodes.front_matter_build import _build_front_matter, _format_front_matter_markdown, _structured_front_matter_from_spec
from report_workflow.state import ReportState


class RenderMetadataTests(unittest.TestCase):
    def test_author_alone_is_visible_but_explicit_byline_is_preserved(self):
        state = ReportState.new('report', [], 'out')
        state.plan['blueprint'] = {}
        state.spec.update({'report_profile': 'custom', 'front_matter': {'author': '王小明'}})
        front = _build_front_matter(state)
        self.assertIn('王小明', _format_front_matter_markdown(front))
        state.spec['front_matter']['author_block'] = '機械系 E14122313 蔡知均'
        self.assertEqual(_build_front_matter(state)['author_block'], '機械系 E14122313 蔡知均')

    def test_creator_prefers_author_and_extracts_name_from_student_byline(self):
        self.assertEqual(_creator_name({'author': '王小明', 'author_block': '機械系 E14122313 蔡知均'}), '王小明')
        self.assertEqual(_creator_name({'author_block': '機械系 E14122313 蔡知均'}), '蔡知均')
        self.assertEqual(_creator_name({'author_block': 'Jane Smith'}), 'Jane Smith')
        self.assertEqual(_structured_front_matter_from_spec({'front_matter': {'author': '王小明'}})['author'], '王小明')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'a.docx'
            Document().save(path)
            _normalize_doc_properties(str(path), creator=_creator_name({'author_block': '機械系 E14122313 蔡知均'}))
            with zipfile.ZipFile(path) as z:
                self.assertIn('<dc:creator>蔡知均</dc:creator>', z.read('docProps/core.xml').decode())

    def test_chinese_proofing_language_is_traditional(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'a.docx'
            Document().save(path)
            _apply_document_language(str(path), 'zh')
            with zipfile.ZipFile(path) as z:
                styles = z.read('word/styles.xml').decode()
            self.assertIn('w:eastAsia="zh-TW"', styles)
            self.assertNotIn('w:eastAsia="zh-CN"', styles)
