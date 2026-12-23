"""FU: every figure and typed citation in the finished prose is in the sources.

FE reads the claim list and FS asks whether the prose repeats it. Neither reads
a sentence for what it adds, so a draft could cite a source that says 8.4 and
print 9.4, state "45% of these students failed" with no citation at all, or
credit "(Smith, 2019)", and every gate passed: the claim list was right and the
document was not (outside test of 4.42.0, 2026-12-23).

This checker reads the text the document is made of -- sentences, headings,
hand-written tables, table captions, figure titles -- with the figure reader
``check-draft`` uses, and looks each figure up in three places, nearest first:

1. the evidence the sentence or its paragraph cites, and the claims that rest on
   that evidence (FE holds each claim to its evidence);
2. the whole evidence ledger, the request and, in a revision, the base document
   -- but only beside the sentence's own words, because across a whole ledger
   almost any number occurs somewhere;
3. nowhere: blocked.

It is a comparison of characters. A wrong figure that the cited evidence also
contains, a range or a bound ("under 5%"), and a figure whose words are changed
around it are not caught here.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..draft_check import (
    FOUND,
    DraftSentence,
    Reading,
    Source,
    SourcePage,
    _mask_non_figures,
    _quotations,
    _quote_segments,
    _markdown_body,
    _decimal_places,
    _unit_parts,
    _sentence_terms,
    _table_rows_as_text,
    check_date,
    check_figure,
    cjk_scale,
    find_quote,
    split_sentences,
    states_amount,
    unit_supports,
)
from .factuality_check import (
    BLOCKING_CLAIM_STATUSES,
    _extract_numbers_with_unit,
    _normalize_for_numbers,
    _spell_out_sentence_numbers,
    _unit_from_header,
    _units_match,
    date_spans,
    numbers_with_spans,
)

_CITE_RE = re.compile(r"\[CITE:([^\]]+)\]", re.IGNORECASE)
_TABLE_RE = re.compile(r"\[TABLE:\s*([^\]\s]+)(?:\s+([^\]]+))?\]", re.IGNORECASE)
_OTHER_MARKER_RE = re.compile(r"\[(?:FIGURE|Source|graphify):[^\]]*\]", re.IGNORECASE)
#: Stands for a [CITE:] marker while a paragraph is cut into sentences: an
#: evidence id is mostly digits, and none of them are the author's.
_CITE_MARK = "\ue000"
#: Stands for the asterisk of 2*pi*sqrt(L/g) while Markdown emphasis is removed.
_TIMES_MARK = "\ue001"
_TIMES_SIGN_RE = re.compile(r"(?<=[A-Za-z0-9)\]])\*(?=[A-Za-z0-9(\[])")

_URL_RE = re.compile(r"(?:https?://|www\.|doi:\s*|10\.\d{4,9}/)[^\s，。；）)\]]+", re.IGNORECASE)
_LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\(((?:https?://|doi:)[^)\s]+)[^)]*\)")
_CODE_SPAN_RE = re.compile(r"`[^`\n]*`")
_FENCE_RE = re.compile(r"^\s*(?:```|~~~).*?^\s*(?:```|~~~)\s*$", re.MULTILINE | re.DOTALL)
_HEADING_RE = re.compile(r"^\s*#{1,6}\s+(.*)$", re.MULTILINE)
_HEADING_ORDINAL_RE = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*[.、)）]?(?=\s)|第\s*[\d一二三四五六七八九十百]+\s*[章節节部分篇]|[（(][\d一二三四五六七八九十]+[)）]|[一二三四五六七八九十]+、)"
)
_REFERENCES_TITLE_RE = re.compile(r"^(?:references|bibliography|works cited|參考文獻|参考文献|參考資料|資料來源)\s*$", re.IGNORECASE)

#: A formula states a law, not a reading: the 4 and the 2s of g = 4π²L/T² are in
#: no data file. Only what an equals sign gives as a plain value is a figure.
_MATH_RE = re.compile(r"\$\$.+?\$\$|(?<![\\$\w])\$(?=[^\s$])[^$\n]*?[^\s$\\]\$(?!\d)", re.DOTALL)
_MATH_VALUE_RE = re.compile(
    r"(?:=|≈|\\approx|\\simeq|\\pm|±)\s*(-?\d[\d,]*(?:\.\d+)?)\s*"
    r"(?=(?:\\[,;:!% ]|~|\s)*(?:\\(?:text|mathrm|rm)\b|\\?%|[,;$]|\\\\|\\(?:approx|pm|quad|qquad)|=|±|≈|$))"
)
_MATH_UNIT_RE = re.compile(r"\\(?:text|mathrm|rm)\s*\{([^}]*)\}")
_EXPONENT_RE = re.compile(r"(?<=[A-Za-z)\]])\s*(?:\^|\*\*)\s*[{(]?-?\d+(?:/\d+)?[})]?")
_COEFFICIENT_RE = re.compile(
    r"(?<![\w.])\d+(?:\.\d+)?(?=\s*[*·×]?\s*(?:π|pi\b|√|sqrt\b|\\pi|\\sqrt)|\s*\*\s*[A-Za-z(])"
)
_FRACTION_COEFFICIENT_RE = re.compile(r"(?<![\w.])\d+/(?=[A-Za-z(√])")
_LIST_NUMBER_RE = re.compile(r"^\s*(?:[（(]\d{1,2}[)）]|\d{1,2}[.、)）](?!\d))\s*")
_INLINE_LIST_NUMBER_RE = re.compile(r"(?:(?<=^)|(?<=[\s:：;；,，、]))[（(]\d{1,2}[)）](?=\s*[^\s\d,，.。;；)）])")
_ISO_STANDARD_RE = re.compile(r"\b(?:ISO|IEC|IEEE|ASTM|ANSI|DIN|JIS|CNS|EN|RFC|SAE|ASME)[ /-]*(?:[A-Z]+[ /-]*)*\d[\d.\-:/]*")

#: Numbers that name a thing or a convention instead of reporting a value: a
#: 95% confidence interval, version 3.12, a 5-point scale, 第3組.
_CONVENTION_RE = re.compile(
    r"\b9[059]\s*%\s*(?=(?:confidence|CI\b|信賴|信心|置信))"
    r"|\b(?:version|ver\.?|v|Python|Windows|MATLAB|Excel|Office|Word)\s*\d+(?:\.\d+)*\b"
    r"|(?<![\d.])\d{1,2}(?=-(?:point|step|page|part|way|item)\b)"
    r"|第\s*\d+"
    # "the 3rd run" is a count up to ten, like "the third run"; "the 17th century" is a period.
    r"|\b(?:1st|2nd|3rd|[4-9]th|10th)\b|\b\d{1,2}(?:st|nd|rd|th)(?=[ -]centur)",
    re.IGNORECASE,
)

#: 「兩成上下」, 「約三成」, 「三分之一左右」: a round share in words that says it is one.
_ROUND_SHARE = r"(?:[一二兩两三四五六七八九]成半?|[二三四五六七八九十]分之[一二兩两三四五六七八九])"
_APPROXIMATE_SHARE_RE = re.compile(
    rf"(?:大約|大概|約莫|约|約|將近|将近|接近|近){_ROUND_SHARE}|{_ROUND_SHARE}(?:上下|左右|出頭|多)"
)
#: 這也表示「哪一段真的走量」這個問題: the marks name an idea, they quote nobody.
_NAMED_IDEA_RE = re.compile(r"\s*(?:這|这|那|的(?:問題|问题|說法|说法|概念|意思|疑問)|一詞|一词)")

_NUMBER_WORDS = {
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_SMALL_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10,
}
_WORD_NUMBER_RE = re.compile(
    r"\b(?:(twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[- ](one|two|three|four|five|six|seven|eight|nine)"
    r"|(" + "|".join(_NUMBER_WORDS) + r"))\b(?!-)",
    re.IGNORECASE,
)
_SMALL_WORD_PERCENT_RE = re.compile(r"\b(" + "|".join(_SMALL_WORDS) + r")(?=\s+per\s?cent\b)", re.IGNORECASE)

#: 「離日本還有一倍」, 「近三年」, 「這兩點」: a Chinese numeral up to ten is ordinary
#: wording, the way "one" to "ten" are in English. 三成 and 三分之一 are figures.
_SMALL_CJK_NUMERAL_RE = re.compile(
    r"(?<![第〇零一二兩三四五六七八九十百千萬万億亿點点幾数數之])[一二兩两三四五六七八九十]"
    r"(?![〇零一二兩三四五六七八九十百千萬万億亿點点成分])"
)
_SMALL_ENGLISH_NUMERAL_RE = re.compile(
    r"\b(?:" + "|".join(_SMALL_WORDS) + r")\b(?!\s*-?\s*(?:per\s?cent|percent|hundred|thousand|million|billion|trillion|point)\b)",
    re.IGNORECASE,
)
#: "The report has 3 sections" counts the document, not the data.
_STRUCTURE_COUNT_RE = re.compile(
    r"(?<![\w.,])\d(?=\s*(?:個|个)?\s*(?:sections?|parts?|chapters?|steps?|questions?|reasons?|points?|goals?|aims?"
    r"|objectives?|recommendations?|limitations?|(?:other|more)\s+(?:measures?|columns?|variables?)|部分|章節|章|節|步驟|問題|理由|原因|重點|目標|目的|建議|限制)(?![A-Za-z]))",
    re.IGNORECASE,
)

#: (Smith, 2019) · (Smith & Lee, 2020; Rae et al., 2021) · （王小明，2020）
_PAREN_RE = re.compile(r"[(（]([^()（）]*?(?:(?:19|20)\d{2}[a-z]?|n\.d\.)[^()（）]*)[)）]")
_PAREN_ITEM_RE = re.compile(
    r"^\s*(?:see(?: also)?|e\.g\.,?|cf\.|參見|見|參考)?\s*(?P<name>[^\d,，;；]{2,80}?(?:,\s*(?:&|and)\s*[^\d,，;；]{2,40})?)"
    r"\s*[,，]?\s*(?P<year>(?:19|20)\d{2}|n\.d\.)[a-z]?(?:\s*[,，:：]\s*(?:pp?\.|頁|第).*)?\s*$"
)
#: Smith (2019) · Smith and Lee (2020) · Hoffmann et al. (2022) · 王小明（2020）
_NARRATIVE_RE = re.compile(
    r"(?P<name>[A-Z][A-Za-zÀ-ž'’\-]+(?:\s+(?:and|&)\s+[A-Z][A-Za-zÀ-ž'’\-]+|\s+et al\.?,?)?|[一-鿿]{2,4}(?:\s*等人?)?)"
    r"\s*[(（]\s*(?P<year>(?:19|20)\d{2})[a-z]?\s*[)）]"
)
_MONTHS = frozenset(
    "january february march april may june july august september october november december "
    "jan feb mar apr jun jul aug sep sept oct nov dec spring summer autumn fall winter "
    "in on since until by from during before after around year fy q".split()
)


_MONTH_NUMBERS = {name: index for index, name in enumerate(
    "january february march april may june july august september october november december".split(), 1)}
_MONTH = "(" + "|".join(name.title() for name in _MONTH_NUMBERS) + ")"
_ENGLISH_DATE_RE = re.compile(
    rf"(?<![\d.])(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MONTH}\b(?:,?\s+(\d{{4}})\b)?"
    rf"|\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}})\b)?"
)
_TENTHS_RE = re.compile(r"(?<![\d一二三四五六七八九十])([1-9一二三四五六七八九])\s*成(?![員立為功本果績長分人熟品就交])")
_SPACED_THOUSANDS_RE = re.compile(r"(?<![\d.,])\d{1,3}(?:[ \u00a0\u2009\u202f]\d{3}){2,}(?![.,]?\d)")
_RAISED_EXPONENT_RE = re.compile(r"(?<=[A-Za-z])[⁺⁻]?[⁰¹²³⁴-⁹]+")


def _canonical(text: str, *, source: bool = False) -> str:
    """One spelling for a figure the draft and the source may write differently."""

    def date(match: re.Match) -> str:
        day, month, year = (
            (match.group(1), match.group(2), match.group(3)) if match.group(1)
            else (match.group(5), match.group(4), match.group(6))
        )
        number = _MONTH_NUMBERS[month.lower()]
        return (f"{year}-{number:02d}-{int(day):02d}" if year else f"{number}/{int(day)}") + f" {month}"

    text = _ENGLISH_DATE_RE.sub(date, text)
    text = re.sub(r"\bminus\s+(?=\d)", "-", text)
    text = re.sub(r"(?<![\d.,])(\d+(?:\.\d+)?)\s+(hundred|million|billion)\b",
                  lambda m: f"{m.group(1)}E{ {'hundred': 2, 'million': 6, 'billion': 9}[m.group(2)] }", text)
    # In a source "10 200 300" may be one number or three columns: read both.
    text = _SPACED_THOUSANDS_RE.sub(
        lambda m: (f"{m.group(0)} " if source else "") + re.sub(r"\s", "", m.group(0)), text)
    text = _TENTHS_RE.sub(lambda m: f"{'一二三四五六七八九'.find(m.group(1)) + 1 or int(m.group(1))}0%", text)
    return _RAISED_EXPONENT_RE.sub(" ", text)


#: What a figure is a figure of, where both sides say: dollars or euros, per cent or points.
_CURRENCY_BEFORE_RE = re.compile(r"(USD|US\$|EUR|€|GBP|£|JPY|CNY|TWD|NT\$)\s*$")
_KIND_AFTER_RE = re.compile(r"\s*(percentage points?|個?百分點|%|per\s?cent|USD|EUR|GBP|JPY|CNY|TWD|euros?|dollars?)", re.IGNORECASE)
_KINDS = {"us$": "usd", "dollar": "usd", "€": "eur", "euro": "eur", "£": "gbp", "nt$": "twd", "per cent": "%",
          "percent": "%", "percentage point": "points", "百分點": "points", "個百分點": "points"}


def _kind(text: str, start: int, end: int) -> str:
    match = _CURRENCY_BEFORE_RE.search(text[max(0, start - 6):start]) or _KIND_AFTER_RE.match(text, end)
    word = match.group(1).lower() if match else ""
    return _KINDS.get(word.rstrip("s"), word.rstrip("s"))


_CONVERSIONS = {("l", "ml"): 1000, ("kg", "g"): 1000, ("g", "mg"): 1000, ("km", "m"): 1000, ("m", "cm"): 100,
                ("m", "mm"): 1000, ("cm", "mm"): 10, ("h", "min"): 60, ("min", "s"): 60, ("kpa", "pa"): 1000}


def _converts(number: str, unit: str, other: str, other_unit: str) -> bool:
    """1.5 L is the source's 1,500 mL."""

    claim, source = _unit_parts(unit), _unit_parts(other_unit)
    factor = _CONVERSIONS.get((claim[0], source[0])) or 1 / _CONVERSIONS.get((source[0], claim[0]), float("inf"))
    if not factor or claim[1:] != source[1:]:
        return False
    slack = 0.5 * 10 ** -_decimal_places(number) + 1e-9
    return abs(float(number.replace(",", "")) - float(other.replace(",", "")) / factor) <= slack


def _computed(number: str, unit: str, stated: list[tuple[str, str]]) -> bool:
    """75% beside "18 of 24", 13 beside 138 and 125: worked out from figures the sentence states."""

    slack = 0.5 * 10 ** -_decimal_places(number) + 1e-9
    value = float(number.replace(",", ""))
    for first, first_unit in stated:
        for second, second_unit in stated:
            a, b = float(first.replace(",", "")), float(second.replace(",", ""))
            percent = _unit_parts(unit)[0] == "%"
            alike = not first_unit or not second_unit or _units_match(first_unit, second_unit)
            if percent and alike and "%" not in (first_unit, second_unit) and 0 < a < b:
                # A share, a fall and a rise.
                if any(abs(value - 100 * part) <= slack for part in (a / b, (b - a) / b, (b - a) / a)):
                    return True
            if a > b and unit and _units_match(unit, first_unit) and _units_match(unit, second_unit):
                if abs(value - (a - b)) <= slack:
                    return True
    return False


_POWER_NAMES = {"2": " hundred", "6": " million", "9": " billion"}
_SCALE_NAMES = {10**3: "千", 10**4: "萬", 10**8: "億", 10**12: "兆"}


def _spaced(unit: str) -> str:
    return f" {unit}" if re.match(r"[A-Za-z]", unit or "") else unit or ""


@dataclass
class Passage:
    """One sentence, heading, caption or title, with the evidence it leans on."""

    text: str
    where: str
    evidence_ids: set[str] = field(default_factory=set)


# ----------------------------------------------------------------------
# Reading the draft
# ----------------------------------------------------------------------

def _split_ids(raw: str) -> set[str]:
    return {part.strip() for part in re.split(r"[,;]", raw or "") if part.strip()}


def draft_passages(merged_text: str, figure_plan: dict | None = None) -> list[Passage]:
    """The draft as the pieces a reader meets, each with its paragraph's citations."""

    text = _FENCE_RE.sub("\n", merged_text or "")
    passages: list[Passage] = []
    section = ""
    for block in re.split(r"\n\s*\n", text):
        lines = block.splitlines()
        while lines and _HEADING_RE.match(lines[0]):
            heading = _HEADING_RE.match(lines.pop(0)).group(1).strip()
            bare = _HEADING_ORDINAL_RE.sub("", heading).strip()
            section = heading
            passages.append(Passage(_CITE_RE.sub("", bare), f"heading “{heading}”"))
        if _REFERENCES_TITLE_RE.match(_HEADING_ORDINAL_RE.sub("", section).strip()):
            continue
        block = "\n".join(lines)
        if not block.strip():
            continue
        paragraph_ids = {cid for raw in _CITE_RE.findall(block) for cid in _split_ids(raw)}
        for table_id, caption in _TABLE_RE.findall(block):
            paragraph_ids.add(table_id)
            if caption.strip():
                passages.append(Passage(caption.strip(), f"table caption in “{section}”", {table_id}))
        block = _OTHER_MARKER_RE.sub(" ", _TABLE_RE.sub(" ", block))
        # The reader can click a link whose address the text does not show.
        block = _LINK_RE.sub(r"\1 \2", block)
        # List items and table rows end where their line does.
        block = re.sub(r"\n(?=\s*(?:[-*+]\s|\d{1,2}[.)、]\s|[（(]\d{1,2}[)）]))", "\n\n", block)
        block = _TIMES_SIGN_RE.sub(_TIMES_MARK, _CITE_RE.sub(_CITE_MARK, block))
        for piece in _markdown_body(block):
            piece = _LIST_NUMBER_RE.sub("", piece)
            for sentence in split_sentences(piece):
                bare = " ".join(sentence.replace(_CITE_MARK, " ").replace(_TIMES_MARK, "*").split())
                if bare:
                    passages.append(Passage(bare, f"“{section}”", set(paragraph_ids)))
    for figure in (figure_plan or {}).get("figures") or []:
        if not isinstance(figure, dict):
            continue
        ids = {str(eid) for eid in figure.get("source_evidence_ids") or figure.get("evidence_ids") or []}
        for key in ("title", "caption", "note"):
            value = str(figure.get(key) or "").strip()
            if value:
                passages.append(Passage(value, f"figure {figure.get('figure_id', '')} {key}".strip(), ids))
    return passages


def _formula_values(match: re.Match) -> str:
    body = match.group(0).strip("$")
    values = []
    for value in _MATH_VALUE_RE.finditer(body):
        unit = _MATH_UNIT_RE.match(re.sub(r"^(?:\\[,;:! ]|~|\s)*", "", body[value.end():]))
        percent = "%" if re.match(r"(?:\\[,;:! ]|\s)*\\?%", body[value.end():]) else ""
        values.append(f"= {value.group(1)}{percent or (' ' + unit.group(1) if unit else '')} ")
    return " " + ", ".join(values) + " "


def _spell_out(text: str) -> str:
    """"forty-five percent" and "twelve trials" as digits; one to ten stay words."""

    def compound(match: re.Match) -> str:
        if match.group(1):
            return str(_NUMBER_WORDS[match.group(1).lower()] + _SMALL_WORDS[match.group(2).lower()])
        return str(_NUMBER_WORDS[match.group(3).lower()])

    text = _WORD_NUMBER_RE.sub(compound, text)
    return _SMALL_WORD_PERCENT_RE.sub(lambda m: str(_SMALL_WORDS[m.group(1).lower()]), text)


def _strip_author_years(text: str) -> str:
    for match in reversed(list(_typed_citation_spans(text))):
        text = text[:match[0]] + " " + text[match[1]:]
    return text


def _figures(text: str) -> tuple[str, list[tuple[str, str, int, int]]]:
    """The figures a passage states: no formula constants, exponents, names or pointers."""

    text = _MATH_RE.sub(_formula_values, text)
    text = _URL_RE.sub(" ", _CODE_SPAN_RE.sub(" ", text))
    text = _strip_author_years(text)
    text = _canonical(_APPROXIMATE_SHARE_RE.sub("某", text))
    text = _SMALL_ENGLISH_NUMERAL_RE.sub("some", _SMALL_CJK_NUMERAL_RE.sub("某", text))
    text = _STRUCTURE_COUNT_RE.sub(" ", _spell_out(_spell_out_sentence_numbers(text)))
    text = _INLINE_LIST_NUMBER_RE.sub(" ", _CONVENTION_RE.sub(" ", _ISO_STANDARD_RE.sub(" ", text)))
    text = _normalize_for_numbers(text)
    for pattern in (_EXPONENT_RE, _COEFFICIENT_RE, _FRACTION_COEFFICIENT_RE):
        text = pattern.sub(lambda m: " " * len(m.group(0)), text)
    return numbers_with_spans(_mask_non_figures(text))


# ----------------------------------------------------------------------
# Reading the evidence
# ----------------------------------------------------------------------

def _evidence_text(entry: dict) -> str:
    """An evidence row in words: a cell beside its column's name and unit."""

    content = str(entry.get("content") or entry.get("quote") or "")
    try:
        record = json.loads(content)
    except (ValueError, TypeError):
        record = None
    if isinstance(record, dict):
        cells = []
        for key, value in record.items():
            unit = _unit_from_header(str(key))
            name, text = str(key).replace("_", " "), str(value).strip()
            bare = re.fullmatch(r"[~≈]?-?[\d,]*\.?\d+(?:[eE][-+]?\d+)?", text)
            cells.append(f"{name}: {text}{' ' + unit if bare and unit else ''}")
        content = "; ".join(cells)
    grid = entry.get("table_grid")
    if isinstance(grid, dict) and grid.get("headers"):
        rows = _table_rows_as_text([grid["headers"], *(grid.get("rows") or [])])
        content = "\n".join([content, *rows])
    return content


def _citation_text(entry: dict) -> str:
    citation = entry.get("citation") if isinstance(entry.get("citation"), dict) else {}
    return " ".join(str(value) for value in citation.values() if isinstance(value, (str, int)))


def _source(name: str, texts: list[str]) -> Source:
    pages = [SourcePage(None, [Reading.of(text)]) for text in texts if text and text.strip()]
    source = Source(Path(name or "source"), pages, "")
    sample = "".join(page.readings[0].text for page in pages[:20])
    source.has_cjk = len(re.findall(r"[一-鿿]", sample)) > 0.05 * max(1, len(sample))
    return source


class Evidence:
    """The ledger, the publishable claims and the request, ready to be searched."""

    def __init__(self, ledger: list[dict], claims: list[dict], extra: dict[str, str] | None = None):
        self.texts: dict[str, str] = {}
        self.names: dict[str, str] = {}
        by_file: dict[str, list[str]] = {}
        originals: list[str] = []
        for entry in ledger:
            if not isinstance(entry, dict):
                continue
            original = _evidence_text(entry)
            text = _canonical(original, source=True)
            evidence_id = str(entry.get("evidence_id") or "")
            name = str(entry.get("source_file_name") or "source")
            self.texts[evidence_id] = text
            self.names[evidence_id] = " ".join([name, _citation_text(entry)])
            by_file.setdefault(name, []).append(text)
            originals.append(original)
            if entry.get("table_id"):
                self.texts.setdefault(str(entry["table_id"]), text)
        self.claims: list[tuple[set[str], str]] = [
            ({str(eid) for eid in claim.get("evidence_ids") or []}, _canonical(str(claim.get("claim_text") or ""), source=True))
            for claim in claims
            if isinstance(claim, dict)
            and str(claim.get("status", "supported")).lower() not in BLOCKING_CLAIM_STATUSES
        ]
        self.extra = {name: text for name, text in (extra or {}).items() if text and text.strip()}
        self.sources = [_source(name, texts) for name, texts in by_file.items()]
        claim_texts = [text for _ids, text in self.claims]
        if claim_texts:
            self.sources.append(_source("claim_matrix.json", claim_texts))
        self.sources += [_source(name, [_canonical(text, source=True)]) for name, text in self.extra.items()]
        # A paper's title in quotation marks is quoted from its citation.
        self.quotable = self.sources + [_source("originals", [*originals, *self.extra.values()])] + [_source("citations", list(dict.fromkeys(self.names.values())))]
        self._figures: dict[str, tuple[str, list]] = {}
        self._bibliography = [
            f"{self.names.get(eid, '')} {text}" for eid, text in self.texts.items()
        ] + list(self.extra.values())
        self._links = " ".join(self._bibliography).lower()

    def _read(self, text: str) -> tuple[str, list[tuple[str, str, int, int]]]:
        if text not in self._figures:
            self._figures[text] = numbers_with_spans(_spell_out(_spell_out_sentence_numbers(text)))
        return self._figures[text]

    def near(self, evidence_ids: set[str]) -> list[str]:
        texts = [f"{self.texts[eid]} {self.names.get(eid, '')}" for eid in evidence_ids if eid in self.texts]
        return texts + [text for ids, text in self.claims if ids & evidence_ids]

    def states_link(self, link: str) -> bool:
        bare = re.sub(r"^(?:https?://)?(?:www\.|dx\.)?(?:doi\.org/|doi:\s*)?", "", link.lower())
        return bare.rstrip(".,;:/") in self._links

    def states_nearby(self, number: str, unit: str, scale: int, texts: list[str], kind: str = "") -> bool:
        for text in texts:
            read, figures = self._read(text)
            for other, other_unit, start, end in figures:
                if kind and _kind(read, start, end) not in ("", kind):
                    continue
                if scale == 1 and _converts(number, unit, other, other_unit):
                    return True
                # "180 respondents" is the source's 180 students; 180 hours is not.
                agree = _units_match(unit, other_unit) or unit_supports(unit, other_unit)
                if agree and states_amount(number, scale, other, cjk_scale(read, end)):
                    return True
        return False

    def cites_exactly(self, number: str, unit: str, scale: int) -> list[str]:
        """Evidence that states this figure, whatever words stand around it."""
        if "." not in number and len(number.strip("0")) < 2 and scale == 1:
            return []
        return [eid for eid in self.names if self.states_nearby(number, unit, scale, [self.texts[eid]])]

    def nearest(self, number: str, texts: list[str]) -> str:
        try:
            target = float(number.replace(",", ""))
        except ValueError:
            return ""
        candidates: dict[str, float] = {}
        for text in texts:
            for other, other_unit, _s, _e in self._read(text)[1]:
                try:
                    candidates.setdefault(f"{other}{_spaced(other_unit)}", abs(float(other.replace(",", "")) - target))
                except ValueError:
                    continue
        return ", ".join(sorted(candidates, key=candidates.get)[:3])

    def names_work(self, surnames: list[str], year: str) -> bool:
        def named(name: str, text: str) -> bool:
            # (Dent, 2025) is not named by "students".
            edge = r"[^\W\d_]" if name.isascii() else r"(?!)"
            return bool(re.search(rf"(?<!{edge}){re.escape(name)}(?!{edge})", text, re.IGNORECASE))

        return any((year in text or year == "n.d.") and all(named(name, text) for name in surnames)
                   for text in self._bibliography)


# ----------------------------------------------------------------------
# Typed citations
# ----------------------------------------------------------------------

def _surnames(name: str) -> list[str]:
    name = re.sub(r"\bet al\b\.?|等人?$|\b(?:see|also)\b", " ", name).strip(" ,，.")
    if re.search(r"[一-鿿]", name):
        return [part for part in re.split(r"[、,，與和及\s]+", name) if len(part) >= 2]
    parts = [part.strip() for part in re.split(r"\s*(?:&|\band\b|,)\s*", name) if part.strip()]
    return [part for part in parts if re.match(r"[A-Z]", part) and not re.fullmatch(r"(?:[A-Z]\.?\s*)+", part)]


def _typed_citation_spans(text: str) -> list[tuple[int, int, str, str, str]]:
    """(start, end, as written, name, year) of each author-year citation typed in the text."""

    found = []
    for match in _PAREN_RE.finditer(text):
        items = []
        for item in re.split(r"[;；]", match.group(1)):
            parsed = _PAREN_ITEM_RE.match(item)
            name = parsed.group("name").strip() if parsed else ""
            words = re.findall(r"[A-Za-z]+", name)
            latin = bool(re.match(r"[A-Z]", name)) and not any(word.lower() in _MONTHS for word in words)
            cjk = bool(re.match(r"[一-鿿]", name)) and re.search(r"[,，]\s*(?:19|20)\d{2}", item)
            if parsed and (latin or cjk):
                items.append((item.strip(), name, parsed.group("year")))
        found += [(match.start(), match.end(), written, name, year) for written, name, year in items]
    taken = [(start, end) for start, end, *_rest in found]
    for match in _NARRATIVE_RE.finditer(text):
        if any(start <= match.start() < end for start, end in taken):
            continue
        name = match.group("name")
        latin = bool(re.match(r"[A-Z]", name)) and name.split()[0].lower() not in _MONTHS
        # 「裝置容量（2025）」 dates a quantity; only 「王小明等人（2020）」 is surely a person.
        if latin or re.search(r"等人?$", name):
            found.append((match.start(), match.end(), match.group(0), name, match.group("year")))
    unique = {}
    for item in sorted(found):
        unique.setdefault((item[0], item[1], item[2]), item)
    return list(unique.values())


# ----------------------------------------------------------------------
# The check
# ----------------------------------------------------------------------

_REMEDY = (
    "Correct it, cite the evidence that states it, make a computed value citable with "
    "register_derived_evidence, or take it out; a figure only the user knows has to be in a source "
    "file or in the request."
)


def check_prose(passages: list[Passage], evidence: Evidence) -> tuple[list[dict], dict]:
    """(blocked results, counts of what was read)."""

    results: list[dict] = []
    seen: set[str] = set()
    counts = {"passages_read": len(passages), "figures_checked": 0, "citations_checked": 0, "quotations_checked": 0,
              "figures_cited_elsewhere": 0}

    for passage in passages:
        # One sentence, one result: four guideline numbers missing from one
        # sentence are one thing to fix.
        problems: list[str] = []
        for _start, _end, written, name, year in _typed_citation_spans(passage.text):
            counts["citations_checked"] += 1
            surnames = _surnames(name) or [name]
            if not evidence.names_work(surnames, year):
                problems.append(
                    f"the citation “{written}” is typed in the text and no source names "
                    f"{' and '.join(surnames)} with {year} (cite with [CITE:<evidence_id>] and the "
                    "tool writes the reference)"
                )
        for phrase, start, end in _quotations(passage.text):
            if passage.text[start:start + 1] == "「" and _NAMED_IDEA_RE.match(passage.text, end):
                continue
            counts["quotations_checked"] += 1
            segments = _quote_segments(phrase)
            if segments and find_quote(phrase, segments, evidence.quotable) is None:
                problems.append(f"the quotation “{phrase}” is not in the sources word for word")
        for link in _URL_RE.findall(passage.text):
            link = re.split(r"[<>\"“”「」『』《》、|]", link)[0].rstrip(".,;:!?'’*_")
            if not evidence.states_link(link):
                problems.append(f"the link {link} is in no source")
        read, figures = _figures(passage.text)
        near = evidence.near(passage.evidence_ids)
        latin, cjk = _sentence_terms(passage.text)
        in_date: set[int] = set()
        for d_start, d_end, date in date_spans(read):
            inside = [i for i, span in enumerate(figures) if d_start <= span[2] < d_end]
            stated = check_date(read[d_start:d_end], date, evidence.sources)
            if stated is not None and stated.status == FOUND:
                in_date.update(inside)
            elif inside:
                in_date.update(inside)
                written = read[d_start:d_end].strip()
                problems.append(f"the date {written} is in no source")
        stated: list[tuple[str, str]] = []
        unplaced: list[tuple[str, str, str]] = []
        for index, (number, unit, start, end) in enumerate(figures):
            counts["figures_checked"] += 1
            if index in in_date:
                continue
            scale = cjk_scale(read, end)
            kind = _kind(read, start, end)
            if evidence.states_nearby(number, unit, scale, near, kind):
                stated.append((number, unit))
                continue
            sentence = DraftSentence(0, passage.text, [(number, unit)], [], latin, cjk, {(number, unit): scale})
            place = check_figure(number, unit, sentence, evidence.sources)
            there = place.location
            if place.status == FOUND and (
                not kind or there is None or _kind(there.reading.text, there.start, there.end) in ("", kind)
            ):
                stated.append((number, unit))
                counts["figures_cited_elsewhere"] += bool(passage.evidence_ids)
                continue
            holders = evidence.cites_exactly(number, unit, scale)
            closest = evidence.nearest(number, near)
            written = re.sub(r"E([269])$", lambda m: _POWER_NAMES[m.group(1)], number)
            label = f"{written}{_SCALE_NAMES.get(scale, '')}{_spaced(unit)}"
            if holders:
                hint = (
                    f" ({', '.join(holders[:3])} states it beside other words: "
                    "cite that if it is what the sentence reports)"
                )
            else:
                hint = f" (the evidence cited there states {closest})" if closest else ""
            unplaced.append((number, unit, f"{label} is in no source beside this sentence's words{hint}"))
        problems += [problem for number, unit, problem in unplaced if not _computed(number, unit, stated)]
        if problems and passage.text not in seen:
            seen.add(passage.text)
            shown = passage.text if len(passage.text) <= 160 else passage.text[:157] + "..."
            results.append({
                "claim_id": "",
                "sentence_id": f"draft text, {passage.where}",
                "status": "blocked",
                "checker": "FU",
                "reason": f"“{shown}”: {'; '.join(dict.fromkeys(problems))}. {_REMEDY}",
            })
    return results, counts


def prose_results(
    merged_text: str,
    evidence_ledger: list[dict],
    claims: list[dict],
    figure_plan: dict | None = None,
    extra: dict[str, str] | None = None,
) -> tuple[list[dict], dict]:
    """Read the draft and check it; ``extra`` is text the user supplied outside the ledger."""

    return check_prose(draft_passages(merged_text, figure_plan), Evidence(evidence_ledger, claims, extra))
