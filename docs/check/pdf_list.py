"""The reference list of a PDF, from the pieces of text pdf.js finds on its pages.

A PDF has no paragraphs, only pieces of text and where they stand. An entry
is told from its wrapped lines by its number, by the hanging indent, or by the
gap above it, in that order. Each page comes as ``[width, pieces]`` and each
piece as ``[text, x, y, width, height]`` with y growing upwards.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise
from statistics import median

import reference_list as rl

#: "[12]", or the "(12)" of the American Chemical Society.
_BRACKET_RE = re.compile(r"^\s*(?:[\[［](?=\d+[\]］])|\((?=\d+\)\s))(\d{1,3})[\]］)]")
#: "[ADG+16]", the keys of BibTeX's alpha style.
_KEY_RE = re.compile(r"^\s*\[[A-Z][\w+*]{0,12}\d\d[a-z]?\]")
_DOT_RE = re.compile(r"^\s*(\d{1,3})[.)、]?\s+(?=\S)")
_AFTER_RE = re.compile(
    r"^\s*(?:(?:[A-Z]|\d+)[.:]?\s+)?(?:appendix|appendices|supplementary|supporting information|acknowledge?ments?|"
    r"author contributions|about the authors?|附錄|附录|致謝|致谢)\b",
    re.IGNORECASE,
)
_CJK = r"[\u3000-\u30ff\u3400-\u9fff\uff00-\uffef]"
_AUTHOR_RE = re.compile(rf"^(?:[^\W\d_][\w'’.\-]*\s?){{1,4}},|^[^\W\d_]\.|^{_CJK}{{2,4}}")
_LINK_TAIL_RE = re.compile(r"(?:https?:|www\.|\b10\.\d{4,9}/|doi\.org)\S*$", re.IGNORECASE)


#: "Miriam Locher is Professor of ...", the authors' lives some journals print last.
_LIFE_RE = re.compile(
    r"^(?:Dr\.? |Prof\.? )?(?:[A-Z][\w.'’\-]*\s){2,5}(?:is|was|received|holds|obtained|works)\s"
    r"(?:an?|the|her|his|Ph\.?D|(?:Full |Associate |Assistant |Senior )?(?:Professor|Lecturer)|currently)\b"
)
_CAPTION_RE = re.compile(r"^(?:Figure|Fig\.|Table|圖|表)\s*[A-Z]?\d+\s*[:.：]")
#: The second half of a compound that keeps its hyphen when a line breaks there.
_COMPOUND_RE = re.compile(
    r"(?:based|aware|free|level|driven|tuning|tuned|trained|training|scale|shot|language|modal|agent|step|time|end|to|of|"
    r"in|the|and|art|supervised|guided|oriented|specific|related|specialized|like|wise|efficient|dimensional|world)\b"
)


@dataclass
class Line:
    text: str
    page: int
    column: int
    x: float
    y: float
    height: float


def _lines(pages: list) -> list[Line]:
    lines: list[Line] = []
    for number, (width, pieces) in enumerate(pages):
        end = None
        for text, x, y, wide, high in pieces:
            if not text.strip():
                continue
            last = lines[-1] if lines and lines[-1].page == number else None
            size = max(high, last.height if last else 0, 1)
            if last is None or end is None or abs(y - last.y) > 0.55 * size or not -size < x - end < 2.5 * size:
                lines.append(Line(text.strip(), number, int(x > width * 0.47), x, y, high))
            else:
                gap = x - end > 0.12 * size and not last.text.endswith(" ")
                last.text += (" " if gap else "") + text
                last.height = max(last.height, high)
            end = x + wide
    return lines


def _bare(text: str) -> str:
    return re.sub(r"[\d\s]+", "", text)


def _without_running_heads(lines: list[Line]) -> list[Line]:
    """Drop page numbers and whatever repeats at the top or bottom of the pages."""

    edge: dict[int, list[float]] = defaultdict(list)
    for line in lines:
        edge[line.page].append(line.y)
    levels = {page: (sorted(set(ys))[:2], sorted(set(ys))[-2:]) for page, ys in edge.items()}
    at_edge = [line for line in lines if any(line.y in side for side in levels[line.page])]
    seen = Counter(key for key, _ in {(_bare(line.text), line.page) for line in at_edge})
    drop = {id(line) for line in at_edge if not _bare(line.text) or len(_bare(line.text)) > 2 and seen[_bare(line.text)] >= 3}
    return [line for line in lines if id(line) not in drop]


def _section(lines: list[Line]) -> list[Line]:
    """The lines under the heading that has the most dated or linked lines after it."""

    def weight(start: int) -> int:
        return sum(bool(rl._YEAR_RE.search(l.text) or rl._LINK_RE.search(l.text)) for l in lines[start + 1 : start + 41])

    heads = [i for i, line in enumerate(lines) if len(line.text) < 40 and rl._HEADING_RE.match(line.text)]
    if not heads:
        return []
    start = max(heads, key=lambda i: (weight(i), i))
    body = lines[start + 1 :]
    if not body:
        return []
    size = median(line.height for line in body[:20])
    kept: list[Line] = []
    for line in body:
        heading = len(line.text) < 80 and not rl._YEAR_RE.search(line.text) and line.height > size * 1.12
        if kept and (heading or (len(line.text) < 80 and _AFTER_RE.match(line.text))):
            break
        kept.append(line)
    return kept


def _numbered_starts(lines: list[Line]) -> set[int] | None:
    """Where 1, 2, 3 ... begin a line; None for a list without numbers."""

    if _KEY_RE.match(lines[0].text):
        return {i for i, line in enumerate(lines) if _KEY_RE.match(line.text)}
    for pattern in (_BRACKET_RE, _DOT_RE):
        first = pattern.match(lines[0].text)
        if not first:
            continue
        starts, wanted = {0}, int(first.group(1)) + 1
        for i, line in enumerate(lines[1:], 1):
            found = pattern.match(line.text)
            if found and int(found.group(1)) == wanted:
                starts.add(i)
                wanted += 1
        if len(starts) > 1 or pattern is _BRACKET_RE:
            return starts
    return None


def _placed_starts(lines: list[Line]) -> set[int]:
    left: dict[tuple[int, int], float] = {}
    for line in lines:
        key = (line.page, line.column)
        left[key] = min(left.get(key, line.x), line.x)
    size = median(line.height for line in lines) or 10
    inside = [line.x - left[line.page, line.column] > 0.5 * size for line in lines]
    share = sum(inside) / len(lines)
    if 0.15 < share < 0.95 and not inside[0]:
        return {i for i, deep in enumerate(inside) if not deep}
    if share > 0.05 and inside[0]:
        return {i for i, deep in enumerate(inside) if deep}
    follows = [
        a.y - b.y if (a.page, a.column) == (b.page, b.column) and a.y > b.y else None for a, b in pairwise(lines)
    ]
    gaps = [gap for gap in follows if gap]
    usual = min(gaps, default=0)
    starts = {0}
    for i, gap in enumerate(follows, 1):
        if gap is None:
            if lines[i - 1].text.endswith((".", "。")) and _AUTHOR_RE.match(lines[i].text):
                starts.add(i)
        elif gap > usual * 1.22:
            starts.add(i)
    if len(starts) == 1:  # even spacing, no indent: only the wording is left
        starts |= {
            i for i in range(1, len(lines))
            if _AUTHOR_RE.match(lines[i].text) and re.search(r"[.。]$|https?://\S+$|\d$", lines[i - 1].text)
        }
    return starts


def _join(texts: list[str]) -> str:
    whole = texts[0].strip()
    for text in (t.strip() for t in texts[1:]):
        if not text:
            continue
        if _LINK_TAIL_RE.search(whole) and not (whole[-1].isalnum() and re.match(r"(?:19|20)\d\d[a-z]?\.?$", text)) and (
            whole[-1] in "/-_.=:%" and not re.match(r"[A-Z][a-z]+\s|\(|（", text) or re.match(r"[a-z\d./\-]*[\d/][\w./\-]*\.?$", text)
            or re.match(r"[a-z\d][\w.\-]*/\S*\d", text)  # "https://arxiv.org/ab" + "s/2210.03629. ICLR 2023"
        ):
            whole += text
        elif re.search(r"[^\W\d_]-$", whole) and text[0].islower():
            whole = (whole if _COMPOUND_RE.match(text) and re.search(r"[^\W\d_]{3}-$", whole) else whole[:-1]) + text
        elif re.search(r"[-‐–—/]$", whole) or re.search(rf"{_CJK}$", whole) and re.match(_CJK, text):
            whole += text
        else:
            whole += " " + text
    return " ".join(whole.split())


def references(pages: list) -> list[str]:
    """Every entry of the PDF's reference section, in order."""

    lines = _section(_without_running_heads(_lines(pages)))
    if not lines:
        return []
    numbered = _numbered_starts(lines)
    starts = numbered or _placed_starts(lines)
    entries: list[list[str]] = []
    for i, line in enumerate(lines):
        if i in starts and i and _LIFE_RE.match(line.text) and not rl._YEAR_RE.search(line.text):
            break
        if i in starts or not entries:
            entries.append([line.text])
        else:
            entries[-1].append(line.text)
    out = []
    caption = False
    for entry in entries:
        text = _join(entry)
        # A figure printed between or behind the entries, down to the next entry.
        caption = bool(_CAPTION_RE.match(text)) or caption and not (rl._YEAR_RE.search(text) or rl._LINK_RE.search(text))
        if caption:
            continue
        if numbered:
            text = _BRACKET_RE.sub("", _KEY_RE.sub("", _DOT_RE.sub("", text, count=1), count=1), count=1).strip()
        out.extend(work for work in rl._split_works(text) if len(work) >= 15)
    return out
