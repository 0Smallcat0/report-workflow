"""POST_RENDER_VALIDATE - structural QA for rendered DOCX."""
from __future__ import annotations

import json
import re
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from docx import Document
from lxml import etree

from ..errors import QAHardBlockError
from ..runtime_support import load_jsonl, write_json_artifact
from ..state import ReportState
from .source_tables import resolvable_placeholder_count


MAX_FRONT_MATTER_PARAGRAPHS = 8
MAX_HEADING_ENTRIES = 40
MAX_TABLE_ENTRIES = 25
MAX_TABLE_ROW_PREVIEW_CELLS = 8


def _layout_warnings(doc: Document, docx_path: str, spec: dict) -> list[str]:
    """Inspect advisory layout defects without blocking delivery."""
    warnings = []
    number = re.compile(r"^\s*(\d+(?:\.\d+)*[.、]?|[一二三四五六七八九十]+、)(?:\s+|(?=[一-鿿]))")
    seen = set()
    for para in doc.paragraphs:
        if not _style_name(para).startswith("Heading"):
            continue
        match = number.match(para.text)
        if not match:
            continue
        label = (_style_name(para), match.group(1).rstrip(".、"))
        if label in seen:
            warnings.append(f"duplicate heading number {match.group(1)}: {para.text}")
        seen.add(label)
        next_match = number.match(para.text[match.end():])
        ppr = para._p.pPr
        style_ppr = para.style.element.pPr if para.style is not None else None
        numbered = ((ppr is not None and ppr.numPr is not None) or
                    (style_ppr is not None and style_ppr.numPr is not None))
        if numbered or (next_match and next_match.group(1).rstrip(".、") == match.group(1).rstrip(".、")):
            warnings.append(f"heading may have duplicated numbering: {para.text}")
    with zipfile.ZipFile(docx_path) as archive:
        w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
        document = etree.fromstring(archive.read("word/document.xml"))
        instructions = document.xpath("//*[local-name()='instrText']/text()")
        if spec.get("toc") is not False and any(re.search(r"\bTOC\b", item, re.I) for item in instructions):
            has_entries = bool(document.xpath("//*[local-name()='hyperlink' and starts-with(@*[local-name()='anchor'], '_Toc')]"))
            if not has_entries:
                warnings.append("table of contents field has no cached entries; update the field in Word before delivery")
        requested = str(spec.get("cjk_font") or "").strip()
        if requested:
            styles = etree.fromstring(archive.read("word/styles.xml"))
            fonts = sorted({node.get(f"{{{w}}}eastAsia") for node in styles.iter(f"{{{w}}}rFonts") if node.get(f"{{{w}}}eastAsia")})
            if requested not in fonts:
                warnings.append(f"requested CJK font {requested!r} is absent from styles.xml; East Asian fonts found: {', '.join(fonts) or 'none'}")
    return warnings


def _docx_text_with_tables(doc: Document) -> str:
    parts = [para.text for para in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.append("\t".join(cell.text for cell in row.cells))
    return "\n".join(parts)


def _outline_figure_count(state: ReportState) -> int:
    outline = state.plan.get("outline", {}) or {}
    count = 0
    for section in (outline.get("sections") or {}).values():
        fids = section.get("figure_ids", []) or []
        if isinstance(fids, list):
            count += len(fids)
    return count


def _outline_figure_ids(state: ReportState) -> set[str]:
    outline = state.plan.get("outline", {}) or {}
    ids: set[str] = set()
    for section in (outline.get("sections") or {}).values():
        fids = section.get("figure_ids", []) or []
        if isinstance(fids, list):
            ids.update(str(fid).lower() for fid in fids if str(fid).strip())
    return ids


def _manifest_figures(state: ReportState) -> list[dict]:
    manifest_path = state.output.get("figure_manifest_path", "")
    if not manifest_path or not Path(manifest_path).exists():
        return []
    try:
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)
        figures = manifest.get("figures", [])
        return [f for f in figures if isinstance(f, dict)]
    except Exception:
        return []


def _expected_figure_count(state: ReportState) -> int:
    figures = _manifest_figures(state)
    native_tables = sum(
        1 for f in figures if str(f.get("render_mode") or "") == "native_table"
    )
    image_count = len(figures) - native_tables
    # Outline may declare figures even when no manifest was produced (e.g.
    # matplotlib unavailable, malformed figure_plan.json). Treat outline as an
    # additional upper bound so silently-missing figures surface at render
    # time — minus the figures that legitimately render as native tables.
    return max(image_count, _outline_figure_count(state) - native_tables)


#: A numeric citation in the prose — "[1]", "[2,3]", "[4-6]" — and the entry
#: that answers it, which opens its own line as "[1] ...".
#:
#: Both errors this check can make are not equal, so it is built to make the
#: safe one. A line that merely starts with a marker counts as an entry, which
#: can hide a dangling citation; nothing counts a citation that is not there,
#: which would block a sound report. It under-reports rather than over-blocks.
_NUMERIC_CITATION_RE = re.compile(r"\[(\d{1,3}(?:\s*[,\-–—]\s*\d{1,3})*)\]")
_NUMERIC_REFERENCE_ENTRY_RE = re.compile(r"(?m)^\s*\[(\d{1,3})\]\s+\S")
_CITATION_RANGE_RE = re.compile(r"(\d{1,3})\s*[\-–—]\s*(\d{1,3})")


def _cited_numbers(text: str) -> set[int]:
    """Every reference number the prose points at, ranges expanded."""
    numbers: set[int] = set()
    for match in _NUMERIC_CITATION_RE.finditer(text):
        inner = match.group(1)
        for start, end in _CITATION_RANGE_RE.findall(inner):
            first, last = int(start), int(end)
            if first <= last:
                numbers.update(range(first, last + 1))
        numbers.update(int(part) for part in re.findall(r"\d{1,3}", inner))
    return numbers

#: "Figure 3." opening a paragraph, or "圖 3." — the caption itself. Chinese
#: typesetting ends the number with an ideographic space instead: 「圖 3　標題」.
_FIGURE_CAPTION_RE = re.compile(
    r"^(?:(?:Figure|Fig\.?)\s+|(?:圖|图)\s*)(\d+|[a-z])[:.、．：　]\s*",
    re.IGNORECASE,
)

#: The same figure named inside a sentence — "as Figure 3 shows", "由圖 3 可見".
#: Both of these were English-only, so the three checks built on them — a
#: reference with no caption, references with no embedded figure at all, and
#: references to figures the outline never declared — had never run against a
#: Chinese report. A word boundary does nothing next to CJK, hence the two
#: alternatives rather than one pattern.
#:
#: Guarding only against a following digit let the label swallow the first
#: letter of the next word: "kept in figure metadata rather than recomputed in
#: prose" declared a reference to figure "m", and a finished report was
#: hard-blocked for citing a figure whose caption nobody had written. "the
#: figure shows" would have named figure "s".
#:
#: A trailing \b is the wrong guard here for the same reason a leading one is:
#: CJK counts as word characters, so 圖3可見 has no boundary after the 3 and the
#: Chinese reference this pattern exists to catch would stop matching. What must
#: not follow the id is a Latin letter or another digit. A sub-figure written
#: "Figure 2a" stops being a mention, which is already true of the caption
#: pattern above.
_FIGURE_MENTION_RE = re.compile(
    r"(?:\b(?:Figure|Fig\.?)\s+|(?:圖|图)\s*)(\d+|[a-z])(?![0-9a-z])",
    re.IGNORECASE,
)


#: A figure caption, in either language the renderer produces. The duplicate
#: check matched "Figure 1." only, so a Chinese report — the ordinary case
#: here — could carry two captions both reading "圖 1." and pass. The same
#: English-shaped rule that dropped short CJK headings and called a finished
#: Chinese report incomplete, in a third place.
_CAPTION_LABEL_RE = re.compile(
    r"^((?:Figure|Fig\.?|圖|图)\s*\d+[.、．:：]?\s+[^.。]+[.。]?)",
    re.IGNORECASE,
)


def _figure_build_error_hint(state: ReportState) -> str:
    """Why the figure never arrived, if the builder already recorded it.

    FIGURE_BUILD writes its failures into the manifest and carries on. That
    reason is the one thing an author needs and it was going unread.
    """
    manifest_path = state.output.get("figure_manifest_path", "")
    if not manifest_path or not Path(manifest_path).exists():
        return ""
    try:
        with open(manifest_path, encoding="utf-8") as f:
            manifest = json.load(f)
    except Exception:
        return ""
    errors = [str(e).strip() for e in (manifest.get("errors") or []) if str(e).strip()]
    if not errors:
        return ""
    return " — figure build reported: " + "; ".join(errors[:3])


def _figure_shortfall_hint(
    state: ReportState, docx_text: str, outline_figure_ids: set[str]
) -> str:
    """Explain why figures are missing, using ids the run already knows.

    A count on its own gives the author nothing to act on. The usual cause is
    an id mismatch: the draft cites a figure id the builder never assigned, so
    the placeholder is copied through unreplaced and the DOCX carries no image.
    Both halves of that mismatch are already in hand here.
    """
    built_ids = [
        str(figure.get("figure_id", "")).strip()
        for figure in _manifest_figures(state)
        if str(figure.get("figure_id", "")).strip()
    ]
    unresolved = sorted(set(re.findall(r"\[FIGURE:\s*([^\]\s]+)", docx_text, re.IGNORECASE)))

    parts: list[str] = []
    if unresolved:
        parts.append(
            "unresolved placeholder(s) " + ", ".join(f"[FIGURE:{fid}]" for fid in unresolved)
        )
    unknown = sorted(fid for fid in outline_figure_ids if fid not in {b.lower() for b in built_ids})
    if unknown:
        parts.append("outline figure_ids with no built figure: " + ", ".join(unknown))
    if not parts and built_ids:
        # Nothing is malformed — the figures were built and simply never
        # referenced. Saying so is the difference between an author looking for
        # a typo and an author placing a figure.
        parts.append(
            "no section references them; place [FIGURE:<id>] where the figure "
            "belongs, or drop the figure"
        )
    if not parts:
        return ""
    built = ", ".join(built_ids) if built_ids else "none"
    return f" — {'; '.join(parts)}. Built figure ids: {built}."


def _expected_table_count(state: ReportState) -> int:
    count = sum(
        1
        for f in _manifest_figures(state)
        if str(f.get("render_mode") or "") == "native_table"
    )
    draft_path = state.drafts.get("publication_style_draft") or state.drafts.get("merged_draft_cited_md")
    if draft_path and Path(draft_path).exists():
        markdown = Path(draft_path).read_text(encoding="utf-8")
        count += len(re.findall(r"^\|.+\|\s*$\n^\|?\s*:?-{3,}", markdown, re.MULTILINE))
        # A [TABLE:] marker becomes a real Word table at render, after this
        # draft was written. Counting only the markdown grids would expect
        # fewer tables than the document carries and fail a correct render.
        count += resolvable_placeholder_count(
            markdown, load_jsonl(state.sources.get("evidence_ledger_path", ""))
        )
    return count


def _clean_preview(text: str, limit: int = 160) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3].rstrip() + "..."


def _style_name(paragraph: Any) -> str:
    try:
        return paragraph.style.name or "unknown"
    except Exception:
        return "unknown"


def _paragraph_style_counts(doc: Document) -> dict[str, int]:
    counts = Counter(_style_name(para) for para in doc.paragraphs)
    return dict(sorted(counts.items()))


def _heading_summary(doc: Document) -> list[dict[str, Any]]:
    headings: list[dict[str, Any]] = []
    for index, para in enumerate(doc.paragraphs):
        style_name = _style_name(para)
        if not style_name.startswith("Heading"):
            continue
        text = _clean_preview(para.text)
        if not text:
            continue
        headings.append({
            "paragraph_index": index,
            "style": style_name,
            "text": text,
        })
        if len(headings) >= MAX_HEADING_ENTRIES:
            break
    return headings


def _table_summaries(doc: Document) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for index, table in enumerate(doc.tables):
        row_count = len(table.rows)
        column_count = max((len(row.cells) for row in table.rows), default=0)
        non_empty_cells = 0
        for row in table.rows:
            for cell in row.cells:
                if cell.text.strip():
                    non_empty_cells += 1

        first_row_preview: list[str] = []
        if row_count:
            first_row_preview = [
                _clean_preview(cell.text, 80)
                for cell in table.rows[0].cells[:MAX_TABLE_ROW_PREVIEW_CELLS]
            ]

        summaries.append({
            "table_index": index,
            "rows": row_count,
            "columns": column_count,
            "non_empty_cells": non_empty_cells,
            "first_row_preview": first_row_preview,
        })
        if len(summaries) >= MAX_TABLE_ENTRIES:
            break
    return summaries


def _existing_report_path(state: ReportState, key: str) -> str:
    path = state.runtime.get(key) or state.output.get(key) or state.qa.get(key)
    if path and Path(path).exists():
        return str(path)
    return ""


def _build_layout_manifest(
    state: ReportState,
    doc: Document,
    docx_path: str,
    issues: list[str],
    expected_tables: int,
    expected_figures: int,
) -> dict[str, Any]:
    path = Path(docx_path)
    front_matter = [
        _clean_preview(para.text)
        for para in doc.paragraphs
        if para.text.strip()
    ][:MAX_FRONT_MATTER_PARAGRAPHS]

    return {
        "job_id": state.job_id,
        "status": "passed" if not issues else "failed",
        "report_profile": state.spec.get("report_profile", ""),
        "renderer_used": state.output.get("renderer_used", "unknown"),
        "docx": {
            "path": str(path),
            "file_size_bytes": path.stat().st_size if path.exists() else 0,
        },
        "counts": {
            "paragraphs": len(doc.paragraphs),
            "tables": len(doc.tables),
            "inline_shapes": len(doc.inline_shapes),
            "expected_tables": expected_tables,
            "expected_figures": expected_figures,
        },
        "paragraph_style_counts": _paragraph_style_counts(doc),
        "front_matter_preview": front_matter,
        "headings": _heading_summary(doc),
        "tables": _table_summaries(doc),
        "related_reports": {
            "post_render_repair_report": _existing_report_path(state, "post_render_repair_report_path"),
            "post_render_validate_report": _existing_report_path(state, "post_render_validate_report_path"),
            "visual_render_check_report": _existing_report_path(state, "visual_render_check_report_path"),
        },
        "issues": list(issues),
    }


def run_post_render_validate(state: ReportState) -> ReportState:
    """Hard-block rendered DOCX defects that require manual repair."""
    docx_path = state.output.get("final_docx_path") or state.output.get("rendered_docx_path")
    if not docx_path or not Path(docx_path).exists():
        raise QAHardBlockError("POST_RENDER_VALIDATE: rendered DOCX is missing")

    doc = Document(docx_path)
    text = _docx_text_with_tables(doc)
    issues: list[str] = []

    expected_figures = _expected_figure_count(state)
    expected_tables = _expected_table_count(state)
    outline_figure_ids = _outline_figure_ids(state)

    # A literal [FIGURE:id] in the deliverable is a defect on its own terms,
    # whatever the counts say. This used to be reachable only through the
    # count comparison below, and when every figure failed to build the
    # expected count fell to zero, matched the zero that were embedded, and
    # the check passed — while the placeholder text shipped in the document
    # the author hands in, under a "validation passed" message.
    leaked = sorted(set(re.findall(r"\[FIGURE:\s*([^\]\s]+)", text, re.IGNORECASE)))
    if leaked:
        issues.append(
            "unrendered placeholder(s) left in the document: "
            + ", ".join(f"[FIGURE:{fid}]" for fid in leaked)
            + _figure_build_error_hint(state)
        )

    if len(doc.inline_shapes) < expected_figures:
        issues.append(
            f"expected {expected_figures} embedded figure(s), found {len(doc.inline_shapes)}"
            + _figure_shortfall_hint(state, text, outline_figure_ids)
        )
    if len(doc.tables) < expected_tables:
        issues.append(f"expected {expected_tables} Word table(s), found {len(doc.tables)}")
    reference_heading_count = sum(
        1 for para in doc.paragraphs
        if para.style.name.startswith("Heading") and para.text.strip().lower() == "references"
    )
    if reference_heading_count > 1:
        issues.append(f"duplicate References headings found: {reference_heading_count}")

    figure_caption_labels: set[str] = set()
    for para in doc.paragraphs:
        text = " ".join(para.text.split())
        match = _CAPTION_LABEL_RE.match(text)
        if not match:
            continue
        label = match.group(1).lower()
        if label in figure_caption_labels:
            issues.append(f"duplicate figure caption label: {match.group(1)}")
            break
        figure_caption_labels.add(label)

    leakage_patterns = [
        (r"\[CITE:", "unresolved CITE marker"),
        (r"\[Source:", "unresolved Source marker"),
        (r"\[FIGURE:", "unresolved FIGURE marker (figure not rendered)"),
        (r"\[TABLE:", "unresolved TABLE marker (source table not placed)"),
        (r"\[graphify:", "unresolved graphify marker"),
        (r"source_corpus|claim_matrix|evidence_ledger", "internal artifact leakage"),
        (r"Revise the existing academic report|Use revised_report\.md", "prompt residue"),
        (r"author@example\.com|Independent Researcher|\{\.Title\}", "template metadata leakage"),
        (r"Research Author|Research University|research@university\.edu", "generic research metadata leakage"),
        (r"traceability appendix|End of Main Report|Appendix E|Appendices A and B", "appendix leakage"),
    ]
    for pattern, label in leakage_patterns:
        if re.search(pattern, text, re.IGNORECASE):
            issues.append(label)

    front_paras = [para.text.strip() for para in doc.paragraphs if para.text.strip()][:8]
    front_text = "\n".join(front_paras)
    if "**" in front_text:
        issues.append("front matter contains leftover Markdown bold marker")
    if re.search(r"\[(?:Author Name|University|email@domain\.com|Your Name|INSERT .+?)\]", front_text, re.IGNORECASE):
        issues.append("front matter contains placeholder metadata")

    # The same question the figure checks below ask, asked of citations: a
    # marker in the prose must point at an entry the reader can find. Reference
    # curation drops entries after the markers are bound and nothing rebinds
    # them, so a lab report shipped thirteen [1] markers over a bibliography
    # that had been emptied — qa_decision: pass, in a tool whose whole promise
    # is that a claim traces to its source.
    cited_numbers = _cited_numbers(text)
    if cited_numbers:
        listed_numbers = {
            int(m.group(1)) for m in _NUMERIC_REFERENCE_ENTRY_RE.finditer(text)
        }
        dangling = sorted(cited_numbers - listed_numbers)
        if dangling:
            issues.append(
                "citation markers with no reference entry: "
                + ", ".join(f"[{number}]" for number in dangling)
            )

    caption_ids: set[str] = set()
    mention_ids: set[str] = set()
    for para in doc.paragraphs:
        para_text = " ".join(para.text.split())
        # Matched before whitespace is folded, which would turn the
        # ideographic space that ends a Chinese caption number into a plain one.
        caption_match = _FIGURE_CAPTION_RE.match(para.text.strip())
        if caption_match:
            caption_ids.add(caption_match.group(1).lower())
            continue
        mention_ids.update(m.group(1).lower() for m in _FIGURE_MENTION_RE.finditer(para_text))

    if mention_ids:
        missing_captions = sorted(mention_ids - caption_ids)
        if missing_captions:
            issues.append("figure references without matching captions: " + ", ".join(missing_captions))
        if len(doc.inline_shapes) == 0:
            issues.append("figure references present but no embedded figures found")
        # A mention names the figure by its printed number ("見圖 1"), which the
        # renderer assigns in document order; an outline declares plan ids. The
        # two coincide only when the plan happens to be numbered 1..n, so
        # comparing them rejected a correct document whose one kept figure was
        # plan id 2 and printed as 圖 1 — while the section brief tells authors
        # to reference figures by their number. Captions carry the printed
        # numbers, so the caption check above is what catches a dangling
        # mention; what is left to verify is that every declared figure exists.
        built_figure_ids = {
            str(figure.get("figure_id", "")).strip().lower()
            for figure in _manifest_figures(state)
        }
        undeclared = sorted(outline_figure_ids - built_figure_ids)
        if undeclared:
            issues.append("outline figure_ids with no built figure: " + ", ".join(undeclared))

    report = {
        "job_id": state.job_id,
        "paragraph_count": len(doc.paragraphs),
        "table_count": len(doc.tables),
        "inline_shape_count": len(doc.inline_shapes),
        "expected_table_count": expected_tables,
        "expected_figure_count": expected_figures,
        "issues": issues,
        "warnings": _layout_warnings(doc, docx_path, state.spec),
        "status": "passed" if not issues else "failed",
    }
    state.runtime["post_render_validate_report_path"] = write_json_artifact(
        state, "post_render_validate_report.json", report
    )
    layout_manifest = _build_layout_manifest(
        state,
        doc,
        docx_path,
        issues,
        expected_tables,
        expected_figures,
    )
    state.runtime["post_render_layout_manifest_path"] = write_json_artifact(
        state, "post_render_layout_manifest.json", layout_manifest
    )
    state.output["post_render_layout_manifest_path"] = state.runtime["post_render_layout_manifest_path"]
    if issues:
        raise QAHardBlockError("POST_RENDER_VALIDATE: " + "; ".join(issues))
    return state
