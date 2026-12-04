"""The register gate catches what shipped, and leaves what should ship alone.

Every string in FROM_A_DELIVERED_DOCUMENT reached a delivered .docx through the
whole pipeline — claim verification, factuality, lint, publish — because the only
tone check in the tool returns immediately unless the profile is
`admissions_report`.

MUST_SURVIVE is the other half, and matters more: a gate that also refuses good
prose gets switched off. A quoted requirement is the question the report answers;
a results table naming a measured value is the report doing its job.
"""
import unittest

from report_workflow.nodes.register_gate import find_register_issues, first_person_section_titles


FROM_A_DELIVERED_DOCUMENT: tuple[tuple[str, str], ...] = (
    ("導師 2026-08-28：「辛苦你研究如何提高回購事件的收益率」。", "chat attribution"),
    ("指派內容原話：完成 2 個回測。", "chat attribution"),
    ("也就是說這 105 筆裡還有東西，而我兩次都沒把它命名出來。", "first-person process narration"),
    ("還有一件要自己認的事：分類做了兩版，第一版把 244 筆丟進其他。", "development-process confession"),
    ("這條是因為第一版差點用錯欄位。", "development-process confession"),
    ("| 離場條件 | ❌ 二十個格子全部比固定持有差 |", "emoji"),
    ("要一句話：能提高的是買什麼。", "blog connective"),
    ("一句話：能提高的是買什麼。", "blog connective"),
    ("總結一句話：能提高的是買什麼。", "blog connective"),
    ("結果很清楚，一句話：能提高的是買什麼。", "blog connective"),
    ("At first I mislabelled the column, then corrected it.", "development-process confession"),
)

MUST_SURVIVE: tuple[str, ...] = (
    "> 回购、增持相关事件辛苦用东财的 7×24 小时数据做一个回测，离场条件自己定。",
    "| 固定持有（基準） | +0.98% | — | +1.16% | — |",
    "離場條件在任務規則裡未指定，是唯一可自訂的環節。",
    "每一桶有自己的無條件對照，事件均值減掉同批股票隨機時點的均值才是事件效應。",
    "滯後 60 分鐘、持有 5 交易日時，固定持有的單筆平均淨收益為 0.98 個百分點。",
    "The residual bucket holds information this round did not isolate.",
    "```\nprint('我')\n```",
    # 37-23 (2026-11-28): 「一句話：」 as the object of a verb introduces a
    # quotation, not a blog-style summary; the gate refused a course report.
    "這堂課讓人記住一句話：「替代方法不是為了省錢。」",
    "講者最後留下一句話：動物實驗要有正當理由。",
)


class RegisterGateTests(unittest.TestCase):
    def test_every_shipped_violation_is_caught(self):
        for text, label in FROM_A_DELIVERED_DOCUMENT:
            with self.subTest(text=text):
                issues = find_register_issues(text)
                self.assertTrue(issues, f"not caught: {text}")
                self.assertTrue(
                    any(label in issue for issue in issues),
                    f"caught as the wrong kind: {issues}",
                )

    def test_report_prose_is_left_alone(self):
        for text in MUST_SURVIVE:
            with self.subTest(text=text):
                self.assertEqual(
                    find_register_issues(text), [],
                    "a gate that refuses good prose gets switched off",
                )

    def test_the_issue_names_the_line_and_the_remedy(self):
        issue = find_register_issues("要一句話：能提高的是買什麼。")[0]
        self.assertIn("line 1", issue)
        self.assertIn("blog connective", issue)
        self.assertIn("state the point", issue)

    def test_issue_identifies_section_and_complete_sentence_without_citations(self):
        issue = find_register_issues(
            "# 施政目標\n前句。[CITE:E_123]我設定三個目標。下一句。",
            section_ids={"施政目標": "objectives"},
        )[0]
        self.assertIn("section objectives", issue)
        self.assertIn("我設定三個目標。", issue)
        self.assertNotIn("CITE", issue)
        self.assertIn('"voice": "first_person"', issue)


class FirstPersonVoiceTest(unittest.TestCase):
    """A section that declares ``voice: first_person`` may say 我; nothing else changes."""

    DRAFT = "\n\n".join((
        "# 一、前言", "整理下來，我覺得這堂課在講同一件事。",
        "# 三、心得", "這堂課讓我印象最深的是皮膚過敏的 AOP。",
        "## 小節", "我想到失效分析。",
        "這條是因為第一版差點用錯欄位。",
        "# 四、附錄", "我把資料放在這裡。",
    ))
    OUTLINE = {"sections": {
        "executive_summary": {"title": "一、前言"},
        "recommendations": {"title": "三、心得", "voice": "first_person"},
    }}

    def test_declared_section_and_its_subsections_may_use_first_person(self):
        titles = first_person_section_titles(self.OUTLINE)
        self.assertEqual(titles, {"三、心得"})
        issues = find_register_issues(self.DRAFT, titles)
        first_person = [i for i in issues if "first-person" in i]
        self.assertEqual(len(first_person), 2, issues)  # 前言 and 附錄 only
        self.assertTrue(any("我覺得這堂課" in i for i in first_person))
        self.assertTrue(any("我把資料" in i for i in first_person))

    def test_other_patterns_still_apply_inside_a_voiced_section(self):
        issues = find_register_issues(self.DRAFT, first_person_section_titles(self.OUTLINE))
        self.assertTrue(any("development-process confession" in i for i in issues), issues)

    def test_no_declaration_keeps_the_old_behaviour(self):
        issues = find_register_issues(self.DRAFT)
        self.assertEqual(sum("first-person" in i for i in issues), 4, issues)

    def test_title_falls_back_to_the_blueprint(self):
        outline = {"sections": {"recommendations": {"voice": "first_person"}}}
        blueprint = {"sections": {"recommendations": {"title": "Recommendations", "title_zh": "建議事項"}}}
        self.assertEqual(first_person_section_titles(outline, blueprint), {"Recommendations", "建議事項"})


if __name__ == "__main__":
    unittest.main()
