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


def _template_doc_with_front_matter(tmpdir, title, byline):
    """A DOCX built on the shipped template: Title, a byline, a heading, body."""
    from pathlib import Path

    from docx import Document

    from report_workflow.nodes.docx_render import _REFERENCE_DOC

    doc = Document(str(_REFERENCE_DOC))
    body = doc.element.body
    for paragraph in list(doc.paragraphs):
        body.remove(paragraph._element)
    doc.add_paragraph(title, style="Title")
    doc.add_paragraph(byline, style="First Paragraph")
    doc.add_paragraph("一、前言", style="Heading 1")
    doc.add_paragraph(byline, style="First Paragraph")
    path = Path(tmpdir) / "final.docx"
    doc.save(str(path))
    return path


class RenderedDocxCarriesNoTemplateLeftovers(unittest.TestCase):
    """37-23 and 37-05: what a published DOCX inherited from the template.

    docProps/app.xml was the template's own — TotalTime 6, Words 83,
    「Microsoft Word 12.0.0」 — so Windows showed six minutes of editing and 83
    words for a five-page report; core.xml had an empty title and author; the
    byline under the title was styled as body text (indented, left-aligned).
    All three were fixed by hand after publish.
    """

    def test_doc_properties_describe_this_document(self):
        import tempfile
        import zipfile

        from report_workflow.nodes.docx_render import _normalize_doc_properties

        with tempfile.TemporaryDirectory() as tmpdir:
            path = _template_doc_with_front_matter(tmpdir, "實驗動物學的現在與未來", "機械系 E14122313 蔡知均")
            _normalize_doc_properties(str(path), "實驗動物學的現在與未來", "機械系 E14122313 蔡知均")
            with zipfile.ZipFile(path) as z:
                app = z.read("docProps/app.xml").decode("utf-8")
                core = z.read("docProps/core.xml").decode("utf-8")
            self.assertNotIn("<TotalTime>6</TotalTime>", app)
            self.assertNotIn("<Words>83</Words>", app)
            self.assertNotIn("Microsoft Word 12.0.0", app)
            self.assertIn("實驗動物學的現在與未來</dc:title>", core)
            self.assertIn("機械系 E14122313 蔡知均</dc:creator>", core)

    def test_byline_under_the_title_gets_the_author_style(self):
        import tempfile

        from docx import Document

        from report_workflow.nodes.docx_render import _style_front_matter_bylines

        with tempfile.TemporaryDirectory() as tmpdir:
            path = _template_doc_with_front_matter(tmpdir, "標題", "機械系 E14122313 蔡知均")
            self.assertTrue(_style_front_matter_bylines(str(path), {"author_block": "機械系 E14122313 蔡知均"}))
            styles = [p.style.name for p in Document(str(path)).paragraphs]
            self.assertEqual(styles[1], "Author")
            # The same words later in the body are not front matter.
            self.assertEqual(styles[3], "First Paragraph")

    def test_template_style_samples_are_not_reported_as_lost_content(self):
        """「Title; Subtitle; Author 在範本不在報告」 named pandoc's style samples."""
        import tempfile
        from pathlib import Path

        from docx import Document

        from report_workflow.nodes.docx_render import _REFERENCE_DOC, _reference_doc_body_carryover

        self.assertEqual(_reference_doc_body_carryover(_REFERENCE_DOC), "")
        with tempfile.TemporaryDirectory() as tmpdir:
            doc = Document(str(_REFERENCE_DOC))
            doc.add_paragraph("國立成功大學 機械工程學系", style="Title")
            path = Path(tmpdir) / "cover.docx"
            doc.save(str(path))
            self.assertIn("國立成功大學 機械工程學系", _reference_doc_body_carryover(path))


class ShippedTemplateHeadingsUseTheirNamedLatinFont(unittest.TestCase):
    """37-05: Title / Heading 1 / Heading 2 named Times New Roman and a theme font.

    In Word the theme attribute wins, so headings' Latin text (「AI」
    「FourBar」) came out sans-serif beside a Times New Roman body.
    """

    def test_no_style_names_both_a_latin_font_and_a_theme_font(self):
        import re
        import zipfile

        from report_workflow.nodes.docx_render import _REFERENCE_DOC

        with zipfile.ZipFile(_REFERENCE_DOC) as z:
            styles = z.read("word/styles.xml").decode("utf-8")
        for fonts in re.findall(r"<w:rFonts[^>]*/>", styles):
            with self.subTest(fonts=fonts):
                self.assertFalse("w:ascii=" in fonts and "w:asciiTheme=" in fonts)
                self.assertFalse("w:hAnsi=" in fonts and "w:hAnsiTheme=" in fonts)


class BrokenToolShimIsNamed(unittest.TestCase):
    """37-05: ~/.local/bin/pdftoppm.cmd launched poppler-25.07.0, since removed.

    The visual check reported only that it was skipped; the author found the
    stale path by reading the shim, and poppler-26.09.0 was installed all along.
    """

    def _shim(self, tmp, target):
        from pathlib import Path

        shim = Path(tmp) / "pdftoppm.cmd"
        shim.write_text(f'@echo off\r\n"{target}" %*\r\n', encoding="utf-8")
        return shim

    def test_a_shim_to_a_missing_exe_falls_back_to_an_installed_one(self):
        import tempfile
        from pathlib import Path

        from report_workflow.nodes.visual_render_check import _resolve_shim_target

        with tempfile.TemporaryDirectory() as tmp:
            installed = Path(tmp) / "poppler-26.09.0" / "Library" / "bin" / "pdftoppm.exe"
            installed.parent.mkdir(parents=True)
            installed.write_bytes(b"")
            missing = Path(tmp) / "poppler-25.07.0" / "Library" / "bin" / "pdftoppm.exe"
            resolved, problem = _resolve_shim_target(
                str(self._shim(tmp, missing)), "pdftoppm.exe", [str(installed)]
            )
            self.assertEqual(Path(resolved), installed)
            self.assertEqual(problem, "")

    def test_with_nothing_installed_the_message_names_the_missing_path(self):
        import tempfile
        from pathlib import Path

        from report_workflow.nodes.visual_render_check import _resolve_shim_target

        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "poppler-25.07.0" / "Library" / "bin" / "pdftoppm.exe"
            shim = self._shim(tmp, missing)
            _resolved, problem = _resolve_shim_target(str(shim), "pdftoppm.exe", [])
            self.assertIn(str(shim), problem)
            self.assertIn(str(missing), problem)
            self.assertIn("does not exist", problem)


class FsReadsChineseNumeralsInTheProse(unittest.TestCase):
    """37-23: claim 「4 段」, sentence 「四段」, FS blocked it.

    The prose is Chinese and writes small counts in characters; the claim
    matrix writes digits. The only way through was to put Arabic digits into
    the student's sentence or take the figure out of the claim. An approximate
    count — 「二三十年」「幾十年」 — is not one number and still does not match.
    """

    def _verdict(self, claim_text, sentence):
        from report_workflow.nodes.factuality_check import run_factuality_check_fs

        matrix = {"claims": [{
            "claim_id": "c1", "claim_text": claim_text, "claim_type": "factual",
            "status": "supported", "evidence_ids": ["E1"],
        }]}
        return run_factuality_check_fs(sentence + " [CITE:E1]。", matrix)[0]

    def test_a_chinese_count_states_the_claimed_digit(self):
        for claim, sentence in (
            ("測試策略分為 4 段。", "整套測試策略分為四段"),
            ("危害分為 4 級。", "危害分為四級"),
            ("一個致癌性試驗要用 12 隻動物。", "一個致癌性試驗要用十二隻動物"),
            ("審查要 120 天。", "審查要一百二十天"),
        ):
            with self.subTest(sentence=sentence):
                verdict = self._verdict(claim, sentence)
                self.assertEqual(verdict["status"], "verified", verdict["reason"])

    def test_an_approximate_count_is_not_read_as_one_number(self):
        for claim, sentence in (
            ("替代方法已發展 20 年。", "替代方法已發展二三十年"),
            ("替代方法已發展 10 年。", "替代方法已發展了幾十年"),
            ("替代方法已發展 30 年。", "替代方法已發展三十多年"),
        ):
            with self.subTest(sentence=sentence):
                self.assertEqual(self._verdict(claim, sentence)["status"], "blocked")


if __name__ == "__main__":
    unittest.main()


TRANSCRIPT = """# 逐字稿

[00:32:16] 這樣你的實驗在
[00:32:17] 就算在一般的行情
[00:32:22] 要 200 萬美金
[00:32:25] 所以算起來是 6.7 千萬台幣
[00:32:28] 你尤其可以去思考一下
[01:29:40] 我們跟廠商說
[01:29:43] 就算你初步認為它很安全
[01:29:46] 你沒有實驗數據去支持
[01:29:48] 也依法不符
[01:29:52] 過去幾十年化學品幾乎都做過動物實驗
"""


class CheckDraftReadsATimestampedTranscript(unittest.TestCase):
    """37-23: three sentences of the finished report came back NOT_FOUND against the transcript they quote."""

    def check(self, sentence):
        import tempfile
        from pathlib import Path

        from report_workflow.draft_check import check_draft, load_source

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "transcript.md"
            path.write_text(TRANSCRIPT, encoding="utf-8")
            results, _others = check_draft([sentence], [load_source(path)])
        return results

    def test_a_figure_in_wan_matches_the_same_figure_in_qian_wan(self):
        results = self.check("老師說，一個致癌性的動物實驗一般行情要 200 萬美金，換算約 6,700 萬台幣。")
        self.assertEqual(["found"], [r.status for r in results], [i.message for r in results for i in r.items])

    def test_a_different_amount_in_another_magnitude_is_still_not_found(self):
        results = self.check("老師說，一個致癌性的動物實驗一般行情要 200 萬美金，換算約 6,800 萬台幣。")
        self.assertEqual(["not_found"], [r.status for r in results])

    def test_an_approximate_span_of_decades_is_not_a_figure(self):
        from report_workflow.draft_check import checkable_sentences

        picked, _others = checkable_sentences(["老師說，過去幾十年化學品幾乎都做過動物實驗。"])
        self.assertEqual([], [s.figures for s in picked if s.figures])

    def test_a_quotation_across_timestamped_lines_is_found(self):
        results = self.check("老師說：「就算你初步認為它很安全，你沒有實驗數據去支持，也依法不符」。")
        self.assertEqual(["found"], [r.status for r in results], [i.message for r in results for i in r.items])

    def test_timestamps_are_not_figures_of_the_source(self):
        from report_workflow.draft_check import Reading

        reading = Reading.of("[01:29:43] 就算你初步認為它很安全\n[0:32:24] 要 200 萬美金")
        self.assertEqual(["200"], [figure[0] for figure in reading.figures])


class CustomProfileTakesTheSectionsTheReportHas(unittest.TestCase):
    """37-23 / 37-05: a course report has 前言、課程內容、心得; custom demanded an abstract, methods and references."""

    def blueprint(self):
        import yaml

        from report_workflow.nodes.blueprint_plan import BLUEPRINTS_DIR

        return yaml.safe_load((BLUEPRINTS_DIR / "custom.yaml").read_text(encoding="utf-8"))

    def test_an_outline_of_three_retitled_sections_is_accepted(self):
        from report_workflow.nodes.section_contract import validate_required_outline_sections

        validate_required_outline_sections(self.blueprint(), {
            "introduction": {"title": "一、前言"},
            "results": {"title": "二、課程內容"},
            "discussion": {"title": "三、心得", "voice": "first_person"},
        })

    def test_the_outline_brief_still_shows_the_sections_to_choose_from(self):
        from report_workflow.nodes.agent_tasks import outline_brief_section_ids

        shown = outline_brief_section_ids(self.blueprint())
        self.assertIn("introduction", shown)
        self.assertIn("discussion", shown)
        self.assertNotIn("references", shown)
