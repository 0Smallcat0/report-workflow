"""REGISTER_GATE - a report is not a work log, whoever it is for.

`ADMISSIONS_TONE_GATE` returns immediately unless the profile is
`admissions_report`, and its four patterns are English admissions phrasing. So a
quantitative backtest report shipped with the chat message that commissioned it
quoted verbatim at the top of a section — name, date, quotation marks — plus
first-person confessions about the author's own iterations, emoji in a results
table, and blog connectives. Every gate in the pipeline passed it.

None of those are admissions problems. They are register problems, and register
is not a function of who the reader is: a report states what was found, not who
asked or how the author got there.

Each pattern here is one that actually reached a delivered document.
"""
from __future__ import annotations

import re
from pathlib import Path

from ..errors import QAHardBlockError
from ..runtime_support import write_json_artifact
from ..state import ReportState


#: (label, pattern, what to write instead). The label is what the author sees.
REGISTER_PATTERNS: list[tuple[str, str, str]] = [
    (
        "chat attribution",
        r"(原話|原话)\s*[:：]|(導師|导师|老師|老师|客戶|客户)\s*\d{4}-\d{2}-\d{2}\s*[:：]"
        r"|\b(?:the client|the reviewer|my (?:advisor|supervisor))\s+said\b",
        "state the question the section answers, not who asked it or when",
    ),
    (
        "first-person process narration",
        r"(?<![自忘無无唯])我(?![們们])|\b(?:I|we)\s+(?:originally|first|then|forgot|missed|realised|realized)\b",
        "report what holds, not how the author arrived at it (a section meant to be in the "
        "author's own voice, such as a course reflection 心得, can set \"voice\": \"first_person\" "
        "on its outline.json entry)",
    ),
    (
        "development-process confession",
        r"第一版|差點|差点|我當時|我当时|忘記了|忘记了"
        r"|\b(?:at first|originally)\s+(?:I|we)\b|\bmy (?:first|earlier) (?:attempt|version)\b",
        "an earlier draft being wrong is not a finding; state the finding",
    ),
    (
        "emoji",
        r"[✅❌⭕\U0001F7E1\U0001F534\U0001F7E2\U0001F535\U0001F4CC\U0001F6E1\U0001F4E6]",
        "use a word: effective / ineffective / limited",
    ),
    (
        "blog connective",
        # 「一句話：」 is a blog connective only where it opens a clause (line
        # start, after punctuation or markup, or after 總結/總之). As the object
        # of a verb -- 「記住一句話：」「留下一句話：」 -- it introduces a quotation,
        # and blocking it refused a course report's own sentence (37-23).
        r"(要一句話|要一句话"
        r"|(?:^|(?<=[\s，。；！？、:：,.;!?（(「『*•\-#>|])|(?<=總結)|(?<=总结)|(?<=總之)|(?<=总之))"
        r"[一二三四五六七八九十]句[話话][:：]"
        r"|先講清楚|先讲清楚|說白了|说白了|老實說|老实说)"
        r"|\b(?:in a nutshell|long story short|let'?s be honest)\b",
        "drop the connective and state the point",
    ),
]

#: Lines that carry someone else's words or machine output on purpose. A quoted
#: requirement is the question the report answers, and a code block is a
#: transcript; neither is the report's own register.
#:
#: A table row is **not** exempt. The emoji that shipped were in a results
#: table, and a table is the report speaking in its own voice.
_EXEMPT_LINE = re.compile(r"^\s*(>|```|~~~)")


def _prose_lines(markdown: str) -> list[tuple[int, str]]:
    """Numbered lines that are the report speaking in its own voice."""
    out: list[tuple[int, str]] = []
    fenced = False
    for number, line in enumerate(markdown.splitlines(), start=1):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced or _EXEMPT_LINE.match(line):
            continue
        out.append((number, line))
    return out


#: The one pattern a section may opt out of. A course reflection (心得) or a
#: policy statement made in the author's own name is written in the first person
#: by definition; blocking every 「我」 there refused the genre itself, and the
#: only way through was to strip the voice the assignment asked for. The other
#: patterns (confessions, emoji, blog connectives) still apply in such a section.
FIRST_PERSON_LABEL = "first-person process narration"

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")


def _heading_key(text: str) -> str:
    return " ".join(str(text or "").split())


def first_person_section_titles(outline: dict | None, blueprint: dict | None = None) -> set[str]:
    """Headings of outline sections that declare ``"voice": "first_person"``."""
    titles: set[str] = set()
    sections = (outline or {}).get("sections") or {}
    if isinstance(sections, list):
        sections = {str(item.get("section_id")): item for item in sections if isinstance(item, dict)}
    blueprint_sections = (blueprint or {}).get("sections") or {}
    for section_id, section in sections.items():
        if not isinstance(section, dict) or section.get("voice") != "first_person":
            continue
        bp = blueprint_sections.get(section_id) or {}
        for title in (section.get("title"), bp.get("title_zh"), bp.get("title")):
            if title:
                titles.add(_heading_key(title))
    return titles


def find_register_issues(markdown: str, first_person_titles: set[str] | frozenset[str] = frozenset(), section_ids: dict[str, str] | None = None) -> list[str]:
    """Every register violation in the document's own prose, as author-facing text.

    Lines under a top-level heading named in ``first_person_titles`` (until the
    next heading of the same or a higher level) are not checked for first-person
    narration; every other pattern still applies to them.
    """
    issues: list[str] = []
    voiced_level: int | None = None
    section_id = ""
    for number, line in _prose_lines(markdown):
        heading = _HEADING.match(line)
        if heading:
            level = len(heading.group(1))
            if section_ids and _heading_key(heading.group(2)) in section_ids:
                section_id = section_ids[_heading_key(heading.group(2))]
            if voiced_level is not None and level <= voiced_level:
                voiced_level = None
            if voiced_level is None and _heading_key(heading.group(2)) in first_person_titles:
                voiced_level = level
        for label, pattern, remedy in REGISTER_PATTERNS:
            if voiced_level is not None and label == FIRST_PERSON_LABEL:
                continue
            match = re.search(pattern, line, re.IGNORECASE)
            if not match:
                continue
            start = max((line.rfind(c, 0, match.start()) for c in "。！？!?"), default=-1) + 1
            end = next((i + 1 for i in range(match.end(), len(line)) if line[i] in "。！？!?"), len(line))
            sentence = re.sub(r"\[CITE:[^\]]*\]", "", line[start:end]).strip()
            location = f"section {section_id}" if section_id else f"line {number}"
            issues.append(
                f"{location}: {label} — 「{sentence}」; {remedy}"
            )
    return issues


def run_register_gate(state: ReportState) -> ReportState:
    """Block work-log register in the drafted document, for every profile."""
    draft_path = (
        state.drafts.get("publication_style_draft")
        or state.drafts.get("merged_draft_cited_md")
        or state.drafts.get("merged_draft_md")
    )
    if not draft_path or not Path(draft_path).exists():
        state.runtime["register_report_path"] = ""
        return state

    voiced = first_person_section_titles(state.plan.get("outline"), state.plan.get("blueprint"))
    sections = (state.plan.get("outline") or {}).get("sections") or {}
    if isinstance(sections, list):
        sections = {str(item.get("section_id")): item for item in sections if isinstance(item, dict)}
    blueprint = (state.plan.get("blueprint") or {}).get("sections") or {}
    section_ids = {}
    for section_id, section in sections.items():
        if not isinstance(section, dict):
            continue
        bp = blueprint.get(section_id) or {}
        for title in (section.get("title"), bp.get("title_zh"), bp.get("title")):
            if title:
                section_ids[_heading_key(title)] = section_id
    issues = find_register_issues(Path(draft_path).read_text(encoding="utf-8"), voiced, section_ids)
    report = {
        "job_id": state.job_id,
        "status": "passed" if not issues else "failed",
        "issues": issues,
    }
    state.runtime["register_report_path"] = write_json_artifact(
        state, "register_report.json", report
    )
    if issues:
        raise QAHardBlockError("REGISTER_GATE: " + "; ".join(issues[:8]))
    return state
