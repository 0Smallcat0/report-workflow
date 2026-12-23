"""FACTUALITY_CHECK node - verify claim/evidence/sentence linkage.

IMPORTANT data source note:
  - claim_matrix is read from claim_matrix.json on disk (NOT from state.plan.claim_matrix)
  - evidence_ledger is read from state.sources["evidence_ledger_path"] on disk (NOT from checkpoint)
  - factuality_report.json is written fresh each run to the job run directory

When debugging FE failures: edit claim_matrix.json and evidence_ledger.jsonl directly.
Checkpoint files are NOT read by this node.
"""
import itertools
import json
import re
import unicodedata
from collections.abc import Iterable
from pathlib import Path

from ..errors import QAHardBlockError
from ..runtime_support import run_dir_for
from ..state import ReportState, WORKFLOW_RUNS_DIR

BLOCKING_CLAIM_STATUSES = {"blocked", "unverified", "disputed"}


def _load_jsonl(path: str) -> list[dict]:
    rows = []
    if not path or not Path(path).exists():
        return rows
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                payload = json.loads(line)
                if isinstance(payload, dict) and "_contract" in payload:
                    continue
                rows.append(payload)
    return rows


def _load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        payload = json.load(f)
    return payload if isinstance(payload, dict) else {}


def _claim_id(claim: dict) -> str:
    return claim.get("claim_id") or claim.get("id") or ""


def _default_allowed_claim_types(evidence_type: str) -> list[str]:
    return {
        "quantitative": ["factual", "statistical"],
        "qualitative": ["factual", "qualitative"],
        "methodological": ["factual", "methodological"],
        "contextual": ["factual", "qualitative", "contextual"],
    }.get(evidence_type, ["factual"])


def _allowed_claim_types(evidence: dict) -> list[str]:
    explicit = evidence.get("allowed_claim_types")
    allowed = set(explicit) if explicit else set(_default_allowed_claim_types(evidence.get("evidence_type", "")))

    source_role = evidence.get("source_role", "")
    if source_role in {"graph_analysis", "research_document", "primary_source", "internal_project_source"}:
        allowed.update({"factual", "qualitative", "methodological", "contextual"})
    elif source_role == "code_artifact":
        allowed.update({"factual", "qualitative", "methodological", "contextual", "implementation"})

    return sorted(allowed)


def run_factuality_check_fa(
    sentence_map: list[dict],
    claim_matrix: dict,
    evidence_ledger: list[dict] | None = None,
) -> list[dict]:
    """Verify deterministic claim/evidence/sentence linkage."""
    claims = claim_matrix.get("claims", [])
    evidence_by_id = {
        evidence.get("evidence_id"): evidence
        for evidence in (evidence_ledger or [])
        if evidence.get("evidence_id")
    }
    sentence_claim_ids = {
        claim_id
        for sent in sentence_map
        for claim_id in sent.get("claim_ids", [])
    }
    sentence_evidence_ids_by_claim: dict[str, set[str]] = {}
    for sent in sentence_map:
        for claim_id in sent.get("claim_ids", []):
            sentence_evidence_ids_by_claim.setdefault(claim_id, set()).update(sent.get("evidence_ids", []))

    results = []
    for claim in claims:
        claim_id = _claim_id(claim)
        claim_evidence_ids = set(claim.get("evidence_ids", []))
        reasons = []

        if not claim_id:
            reasons.append("Claim is missing claim_id")
        claim_status = str(claim.get("status", "supported")).lower()
        if claim_status in BLOCKING_CLAIM_STATUSES:
            reasons.append(f"Claim status is not publishable: {claim_status}")
        if not claim_evidence_ids:
            reasons.append("No evidence mapped to claim")
        if claim_id and claim_id not in sentence_claim_ids:
            reasons.append("Claim does not appear in sentence_map")

        missing_evidence = sorted(eid for eid in claim_evidence_ids if eid not in evidence_by_id)
        if evidence_by_id and missing_evidence:
            reasons.append(f"Claim references unknown evidence: {', '.join(missing_evidence)}")

        sentence_evidence_ids = sentence_evidence_ids_by_claim.get(claim_id, set())
        unknown_sentence_evidence = sorted(eid for eid in sentence_evidence_ids if evidence_by_id and eid not in evidence_by_id)
        if unknown_sentence_evidence:
            reasons.append(f"Sentence map references unknown evidence: {', '.join(unknown_sentence_evidence)}")
        if claim_evidence_ids and not (claim_evidence_ids & sentence_evidence_ids):
            reasons.append("Sentence map does not link claim to its evidence")

        claim_type = claim.get("claim_type", "factual")
        unsupported = []
        for evidence_id in sorted(claim_evidence_ids):
            evidence = evidence_by_id.get(evidence_id)
            if not evidence:
                continue
            if claim_type not in _allowed_claim_types(evidence):
                # An id alone leaves the author nothing to act on when several
                # rows of one table answer to it: the message names a row they
                # cannot see and cannot choose between, so the only repair is
                # deleting the citation. Naming the block and the types that
                # row does allow says which row was consulted and what it
                # would accept.
                block_id = evidence.get("block_id") or ""
                allowed = ", ".join(_allowed_claim_types(evidence)) or "none"
                located = f"{evidence_id} ({block_id})" if block_id else evidence_id
                unsupported.append(f"{located} allows: {allowed}")
        if unsupported:
            reasons.append(
                f"Claim type {claim_type!r} is not allowed by evidence: {'; '.join(unsupported)}"
            )

        if reasons:
            results.append({
                "claim_id": claim_id or "<missing>",
                "status": "blocked",
                "checker": "FA",
                "reason": "; ".join(reasons),
            })
        else:
            results.append({
                "claim_id": claim_id,
                "status": "verified",
                "checker": "FA",
                "reason": "Claim/evidence/sentence linkage confirmed",
            })

    return results


def run_factuality_check_fb(
    checked_claims: list[dict],
    claim_matrix: dict,
    evidence_ledger: list[dict] | None = None,
) -> list[dict]:
    """Verify statistical claims are backed by appropriate evidence.

    Uses _allowed_claim_types() which respects explicit allowed_claim_types
    overrides in evidence records, not just the evidence_type field.
    """
    evidence_by_id = {
        evidence.get("evidence_id"): evidence
        for evidence in (evidence_ledger or [])
        if evidence.get("evidence_id")
    }
    claims_by_id = {_claim_id(claim): claim for claim in claim_matrix.get("claims", [])}

    results = []
    for checked in checked_claims:
        if checked["status"] == "blocked":
            results.append(checked)
            continue

        claim = claims_by_id.get(checked["claim_id"], {})
        claim_type = claim.get("claim_type", "factual")
        if claim_type != "statistical":
            results.append(checked)
            continue

        # Check if any linked evidence allows this claim type
        # Use _allowed_claim_types which respects explicit overrides
        linked = [evidence_by_id.get(eid) for eid in claim.get("evidence_ids", [])]
        has_support = any(
            evidence and claim_type in _allowed_claim_types(evidence)
            for evidence in linked
        )
        if has_support:
            results.append({
                **checked,
                "checker": "FA+FB",
                "reason": "Claim/evidence linkage and quantitative support confirmed",
            })
        else:
            results.append({
                "claim_id": checked["claim_id"],
                "status": "blocked",
                "checker": "FB",
                "reason": "Statistical claim lacks quantitative evidence",
            })

    return results


# ----------------------------------------------------------------------
# Fix #5: Content overlap checker
# ----------------------------------------------------------------------


def run_factuality_check_fe(
    checked_claims: list[dict],
    claim_matrix: dict,
    evidence_ledger: list[dict] | None = None,
) -> list[dict]:
    """Verify claim content is grounded in evidence content (not just ID linkage).

    Fix #5: Uses _check_content_overlap() to catch:
    - claims citing numbers/terms absent from evidence
    - statistical claims whose numeric values differ from evidence
    - claims stating more decimal precision than the evidence provides
    - quoted text (4+ chars) not appearing verbatim in evidence
    - non-CJK claims citing CJK-only evidence with no shared vocabulary
    """
    evidence_by_id = {
        ev.get("evidence_id"): ev
        for ev in (evidence_ledger or [])
        if ev.get("evidence_id")
    }
    claims_by_id = {_claim_id(claim): claim for claim in claim_matrix.get("claims", [])}

    results = []
    for checked in checked_claims:
        if checked["status"] == "blocked":
            results.append(checked)
            continue

        claim = claims_by_id.get(checked["claim_id"], {})
        claim_evidence_ids = claim.get("evidence_ids", [])

        if not claim_evidence_ids:
            results.append(checked)
            continue

        # Citing several sources means the claim rests on their union, not on
        # each one alone. Demanding that every cited entry satisfy every check
        # blocked ordinary honest claims: a measurement row carries no prose
        # for the term check, and the method paragraph that produced it
        # carries no number for the numeric check, so citing both failed twice
        # over. A check now counts as failed only when no cited evidence
        # satisfied it. With a single citation this is exactly the old rule.
        examined = 0
        failures: dict[tuple, str] = {}
        failure_counts: dict[tuple, int] = {}
        for evidence_id in claim_evidence_ids:
            evidence = evidence_by_id.get(evidence_id)
            if not evidence:
                continue
            examined += 1
            # One vote per evidence, not per occurrence. The counter used to
            # increment for every finding returned, and a claim that writes the
            # same figure twice -- 「0-10 則」 and 「10-50 則」 name two bands and
            # one number -- produced two findings from a single failing
            # citation. Against two cited entries that alone reached
            # `>= examined`, so the union rule was defeated by repetition: the
            # other citation did state the number, and the claim was blocked
            # anyway. It only ever bit multi-citation claims, which is the case
            # the rule exists to protect.
            findings = _content_overlap_findings(claim, evidence)
            for key in {key for key, _reason in findings}:
                failure_counts[key] = failure_counts.get(key, 0) + 1
            for key, reason in findings:
                failures.setdefault(key, reason)

        all_reasons = [
            reason for key, reason in failures.items()
            if failure_counts[key] >= examined
        ]

        if all_reasons:
            # Three reasons is enough to act on; the rest are counted rather
            # than dropped, because a message that silently stops listing reads
            # as a complete list of what is wrong.
            shown = all_reasons[:3]
            remaining = len(all_reasons) - len(shown)
            reason = "; ".join(shown)
            if remaining:
                reason += f"; and {remaining} further check(s) failed on this claim"
            results.append({
                "claim_id": checked["claim_id"],
                "status": "blocked",
                "checker": "FE",
                "reason": reason,
            })
        else:
            results.append(checked)

    return results


# ----------------------------------------------------------------------
# F2: Provenance-driven wording strength enforcement
# ----------------------------------------------------------------------
# Allowed wording_strength per evidence_grade.
# evidence_grade=high  → may use measured / hedged / weak
# evidence_grade=medium→ may use hedged / weak only
# evidence_grade=low   → may use hedged only
_ALLOWED_WORDING_BY_GRADE = {
    "high": {"measured", "hedged", "weak"},
    "medium": {"hedged", "weak"},
    "low": {"hedged"},
}
_VALID_WORDING_STRENGTHS = {"measured", "hedged", "weak"}


# ----------------------------------------------------------------------
# Fix #5: Claim-evidence content overlap checker
# ----------------------------------------------------------------------
# Verifies that claim content is actually supported by evidence content,
# not just by ID linkage. Catches:
#   - claims citing numbers/terms that don't appear in the evidence
#   - statistical claims whose numeric values/units differ from evidence
#   - quote claims where the quoted text differs from evidence
# ----------------------------------------------------------------------


_NUMERIC_IN_CLAIM_RE = re.compile(
    r"""
    (?<![A-Za-z0-9.])                # boundary without consuming CJK text
    (                                 # number
        \d{1,3}(?:,\d{3})*(?:\.\d+)?(?:[eE][+-]?\d+)?
    )
    \s*                               # supports "5 cm" and "5cm"
    (?![a-zA-Z]')                     # reject possessive: "386's" is not a unit
    (                                 # unit
        [a-zA-Z%\u00b0\u4e00-\u9fff]+(?:/?[a-zA-Z%\u00b0\u4e00-\u9fff]*)?
    )
    """,
    re.VERBOSE,
)


_CJK_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4,
               "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CJK_UNITS = {"十": 10, "百": 100, "千": 1000}
#: A Chinese numeral carrying a unit. Two guards, both learned by breaking
#: the corpus with a first attempt that had neither:
#:
#: "第" marks an ordinal, not a quantity — 第三季 is the third quarter, and
#: reading it as "3 季" made an honest claim about a plan look like a
#: fabricated measurement.
#:
#: The unit is capped at two characters. An unbounded CJK run swallowed the
#: rest of the sentence, so "三季導入" became a number with the unit
#: "季導入", which nothing could ever match.
_CJK_NUMBER_RE = re.compile(
    # 千 in 千克 and 千瓦 belongs to the unit, not a second figure of 1000.
    r"(?<!第)((?:[零〇一二兩三四五六七八九十百]|千(?![克瓦]))+(?:點[零〇一二三四五六七八九]+)?)"
    r"\s*([a-zA-Z%°]+|[一-鿿]{1,2})"
)


#: A character next to a Chinese numeral that makes it an approximation.
_APPROXIMATE_BEFORE = frozenset("幾几數数好")
_APPROXIMATE_AFTER = frozenset("多餘余幾几來来")


def _cjk_numeral_value(text: str) -> float | None:
    """A Chinese numeral as a number, or None when it is not worth guessing.

    The numeric check reads digits, so a claim spelling its number out —
    "降至三點二分鐘" — was never checked against the evidence at all, while
    the same claim written 3.2 was caught. Full-width digits already worked,
    because NFKC folds them; Chinese numerals are a different notation, not a
    different width.

    Deliberately narrow. 萬, 億 and 百分之 are refused rather than guessed at,
    because a wrong reading here does not merely miss a fabrication — it
    blocks an honest claim, which is the worse failure.
    """
    if not text or any(c in text for c in "萬万億亿分"):
        return None
    whole, _, fraction = text.partition("點")
    total = 0
    section = 0
    digit: int | None = None
    for char in whole:
        if char in _CJK_DIGITS:
            # Two digits side by side — 二三十, 三四個 — are an approximate
            # range, not one number: 「二三十年」 read as 30 年. Only 零 may
            # stand next to a digit (一百零五).
            if digit not in (None, 0) and _CJK_DIGITS[char] != 0:
                return None
            digit = _CJK_DIGITS[char]
        elif char in _CJK_UNITS:
            section += (1 if digit is None else digit) * _CJK_UNITS[char]
            digit = None
        else:
            return None
    total = section + (digit or 0)
    if not fraction:
        return float(total)
    places = []
    for char in fraction:
        if char not in _CJK_DIGITS:
            return None
        places.append(str(_CJK_DIGITS[char]))
    return float(f"{total}.{''.join(places)}")


#: Chinese has no spaces, so "the characters after the number" is not a unit —
#: it is the rest of the sentence. The old extractor bound them together and
#: compared the whole token, which meant a claim passed only if it repeated the
#: source's exact character sequence: "8,259美元/噸的低點" never matched the
#: evidence's "8,259美元/噸", and one particle — 的 — was enough to block a
#: true claim. That rewards transcription and punishes paraphrase, which is
#: backwards for a tool whose purpose is helping someone write.
#:
#: A CJK unit is therefore taken from this vocabulary, longest match first, and
#: nothing else after the number is read as a unit. ASCII units keep their word
#: boundary, which never had this problem, so "226 edges" is unaffected.
_CJK_UNIT_WORDS = (
    # time
    "個月", "月", "年", "日", "天", "週", "周", "小時", "小时", "分鐘", "分钟", "秒",
    "季", "季度", "世紀", "世纪",
    # counting / measure words
    "座", "個", "个", "家", "間", "间", "名", "人", "次", "筆", "笔", "件", "台", "部",
    "種", "种", "項", "项", "條", "条", "張", "张", "位", "頁", "页", "章", "節", "节",
    "版", "廠", "厂", "站", "組", "组", "批", "層", "层", "倍", "成",
    # 「分為四段」「四級」「十二隻動物」 (37-23, a course report on animal
    # testing): without these the Chinese numeral had no unit and the claim's
    # 「4 段」 was reported as not stated.
    "段", "級", "级", "隻", "堂", "篇", "題", "题", "歲", "岁",
    # mass / length / volume
    "公噸", "噸", "吨", "公斤", "千克", "公克", "克", "毫克",
    "公里", "公尺", "米", "公分", "釐米", "厘米", "毫米", "公厘",
    "英里", "英尺", "公升", "升", "毫升", "立方公尺", "平方公尺", "坪", "畝", "亩",
    # money
    "美元", "歐元", "欧元", "日圓", "日元", "人民幣", "人民币", "新臺幣", "新台幣",
    "港幣", "港币", "億元", "亿元", "萬元", "万元", "元",
    # physical / rate
    "度電", "度电", "攝氏度", "摄氏度", "度", "百分點", "百分点", "百分比",
    "千瓦", "兆瓦", "瓦", "伏特", "安培", "歐姆", "欧姆", "赫茲", "赫兹",
)

#: Longest first, so 個月 wins over 個 and 公噸 over 噸.
_CJK_UNIT_RE = re.compile(
    r"(?!米[飯饭粉粒酒麵面其色]|升[級级高降溫温]|部分)(?:%s)"
    % "|".join(sorted(_CJK_UNIT_WORDS, key=len, reverse=True))
)

_ASCII_UNIT_RE = re.compile(r"[a-zA-Z%°]+")

#: Words that follow a number in running English without measuring anything.
#: "staffed 24/7 and answers" made "and" the unit of 7, so the same figure
#: written "7 days" or "7×24 with" was a unit mismatch. Lower case only: "A"
#: is still an ampere.
_ENGLISH_FUNCTION_WORDS = frozenset({
    "and", "or", "with", "of", "to", "the", "an", "for", "at", "on", "by",
    "from", "a", "as", "is", "are", "was", "were", "than", "that", "which", "while", "but",
})

#: A number, unit optional. It has to be optional: a date written "2025-06"
#: states two numbers and no unit, and a claim saying "2025 年 6 月" cites both
#: of them. Requiring a unit meant the evidence's 2025 was never extracted at
#: all, so a correct claim about that date could not be matched to it.
#:
#: The comma in the lookbehind is there to stop "1,234" matching at "234" and
#: reporting a number the text does not state. Written as a plain character
#: class it also rejected every number written after a *Chinese* comma: this
#: text is NFKC-normalised first, which folds U+FF0C to ASCII ",", and
#: 「共 544 筆商品列，其中 119 筆無價格」 is an entirely ordinary sentence. So a
#: claim could state a figure in that position, plainly, and the gate would
#: report the drafted sentences as not stating it — on a Chinese report, in the
#: single most common place a number appears. Only a comma with a digit in
#: front of it is a thousands separator; a comma ending a clause is punctuation.
_BARE_NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?<!\d,)(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
)

_APOSTROPHE_SUFFIX_RE = re.compile(r"'[strelmv]|'ll|'ve|'d\b")

#: Masses a greenhouse-gas quantity is weighed in.
_MASS_UNITS = r"(?:g|kg|t|kt|mt|gt|lbs?|公斤|公克|公噸|噸|克|千克)"

#: The gas named between a mass and its denominator: "63 g CO2e/km",
#: "0.467 公斤 CO2e/度", "kg CO2-eq". It says what was weighed, not a different
#: unit, and reading the unit only as far as the space turned "g CO2e/km" into
#: "g" — so the per-kilometre figure could never meet a column in g CO2e/km.
_SPECIES_AFTER_MASS_RE = re.compile(r"[ \t　]*(?:CO2(?:-?eq\.?|e)?|CH4|N2O)(?![A-Za-z0-9])", re.IGNORECASE)

#: The same gas written without a space, "kgCO2e/度": the Latin run stops at the
#: digit and leaves "kgCO" with "2e" behind it.
_GLUED_SPECIES_RE = re.compile(r"^(?P<mass>g|kg|t|kt|mt|gt|lbs?)CO$", re.IGNORECASE)
_GLUED_SPECIES_TAIL_RE = re.compile(r"2(?:-?eq\.?|e)?(?![A-Za-z0-9])", re.IGNORECASE)

#: Either spelling folded out of a normalised unit component.
_SPECIES_IN_UNIT_RE = re.compile(r"^(%s)(?:co2(?:-?eq\.?|e)?|ch4|n2o)$" % _MASS_UNITS)

#: "$0.100 per watt": a denominator English writes as a word.
_PER_WORD_RE = re.compile(r"per[ \t]+([A-Za-z]+)", re.IGNORECASE)


_NOT_A_COUNTER_RE = re.compile(r"[電电記记試试畫画跡迹名]")


def _unit_after(text: str, position: int) -> str:
    """The unit stated immediately after a number, or "" when none is.

    A slash-compound is taken whole — 美元/噸 and MJ/kg are single units, and
    reading only the numerator would let a price per tonne match a price per
    kilogram. A gas named between the mass and the slash — g CO2e/km — is
    read past, so the compound is g/km.

    "$0.100 per watt" is /watt, its numerator the currency in front; read as
    the unit "per" it matched nothing. After a unit, "per" is left alone:
    "28 minutes per note" names what was timed, and a column in minutes
    states that figure.
    """
    rest = text[position:]
    stripped = rest.lstrip(" \t　")
    offset = len(rest) - len(stripped)

    match = _CJK_UNIT_RE.match(stripped) or _ASCII_UNIT_RE.match(stripped)
    if not match:
        return ""
    # 「4060 筆電」 is a laptop, not 4060 records: 筆 opening a word of its own
    # (筆電, 筆記, 筆試, 筆畫) counts nothing.
    if match.group(0) in ("筆", "笔") and _NOT_A_COUNTER_RE.match(stripped, match.end()):
        return ""
    unit = _APOSTROPHE_SUFFIX_RE.sub("", match.group(0))
    # "300 answered" counts nothing: a past-tense verb is no unit.
    if not unit or unit in _ENGLISH_FUNCTION_WORDS or re.fullmatch(r"(?!hundred)[a-z]{4,}ed", unit):
        return ""
    if unit.casefold() == "per":
        per = _PER_WORD_RE.match(text, position + offset)
        return f"/{per.group(1)}" if per else unit

    after = position + offset + match.end()
    glued = _GLUED_SPECIES_RE.match(unit)
    tail_species = _GLUED_SPECIES_TAIL_RE.match(text, after) if glued else None
    if glued and tail_species:
        unit, after = glued.group("mass"), tail_species.end()
    elif re.fullmatch(_MASS_UNITS, unit, re.IGNORECASE):
        species = _SPECIES_AFTER_MASS_RE.match(text, after)
        if species:
            after = species.end()
    if text[after:after + 1] == "/":
        tail = text[after + 1:]
        # After a written slash one character is enough to name the
        # denominator: 元/片 is per piece though no unit list holds 片, and
        # read as 元 it disagreed with a column headed 「售價（元/片）」.
        tail_match = (
            _CJK_UNIT_RE.match(tail) or _ASCII_UNIT_RE.match(tail) or re.match(r"[㐀-鿿]", tail)
        )
        if tail_match:
            unit = f"{unit}/{tail_match.group(0)}"
    return unit


#: A rate written the way Chinese writes one: the denominator first, as
#: "每" plus a measure word. English puts it after the number — "500 USD/t" —
#: and reading only what follows the number found the numerator and dropped
#: the denominator entirely, so "每噸 500 美元" came back as 500 美元 and did
#: not match a claim stating 500 美元/噸.
#:
#: This is the third time the same failure has appeared: a Chinese way of
#: writing a quantity is not recognised, the gate blocks a correct sentence,
#: and the author learns to copy the source instead of writing. Nothing about
#: it is specific to Chinese numerals — "每噸 500 美元" fails with Arabic
#: digits too.
_PER_PREFIX_RE = re.compile(
    r"每\s*(?P<unit>%s)" % _CJK_UNIT_RE.pattern
)

#: How far a "每X" may sit from its number. "每噸的成本結構複雜，售價 500 美元"
#: names a rate in the first clause and a price in the second; they are not one
#: quantity, and joining them would invent a figure nobody wrote.
_PER_PREFIX_MAX_GAP = 8

#: Punctuation that ends the reach of a prefix, whatever the gap.
_CLAUSE_BREAK_RE = re.compile(r"[，。；：！？、,;:!?\n]")

#: Calendar words. "每年 3 月" is a date, not three months per year, and the
#: combination would turn a month into a rate.
_CALENDAR_UNITS = frozenset({"年", "月", "日", "天", "週", "周", "季", "季度", "世紀", "世纪"})

#: Measure words that only count the noun after them. In 每個擺長 / 每位學生 /
#: 每組樣本 the noun is the denominator; the classifier names nothing.
_NOUN_CLASSIFIERS = frozenset({
    "個", "个", "位", "名", "項", "项", "件", "組", "组", "筆", "笔", "種", "种",
    "條", "条", "張", "张", "台", "部", "座", "家", "間", "间", "批", "次",
})


#: Money units that make 「每X ... N 元」 a price per X even across a longer gap.
_MONEY_UNIT_WORDS = frozenset({"元", "美元", "萬元", "億元", "千元", "新台幣", "新臺幣", "台幣", "臺幣", "美金", "人民幣", "歐元", "日圓", "日元"})
_PER_PREFIX_MONEY_GAP = 14


def _per_prefix_unit(text: str, number_start: int, max_gap: int = _PER_PREFIX_MAX_GAP) -> str:
    """The "每X" denominator governing a number, or "" when none does."""
    window = text[max(0, number_start - (max_gap + 6)):number_start]
    match = None
    for candidate in _PER_PREFIX_RE.finditer(window):
        match = candidate
    if match is None:
        return ""
    between = window[match.end():]
    if len(between) > max_gap or _CLAUSE_BREAK_RE.search(between):
        return ""
    # 「每個擺長重複 5 次」 is "for each length, 5 times": 個 is the classifier
    # of the noun that follows it, and that noun is the denominator, not 個.
    # Read as 5 次/個 it met a claim written 「並重複 5 次」 as a unit mismatch,
    # and a lab report's honest procedure sentence was blocked twice — FE and
    # FS — until it was rewritten into the source's word order. A measure
    # word that is a unit (每噸, 每公斤) or stands alone before the number
    # (每人 3 次) still makes a rate.
    unit = match.group("unit")
    if unit in _NOUN_CLASSIFIERS and re.match(r"[㐀-鿿]", between):
        return ""
    # 「每月底依過去 6 個月排序」 is "at each month-end", a point in time: read as
    # 6 個月/月 it was a rate the sentence never states.
    if unit in _CALENDAR_UNITS and re.match(r"[底初末]", between):
        return ""
    return unit


def _combined_unit(text: str, number_start: int, suffix_unit: str) -> str:
    """Join a "每X" denominator to the unit written after the number."""
    prefix = _per_prefix_unit(text, number_start)
    if not prefix and suffix_unit and "/" not in suffix_unit and suffix_unit in _MONEY_UNIT_WORDS:
        # 「每度平均售電價格約為 3.9674 元」: the denominator sits further from the
        # number than the usual gap because the sentence names what is priced.
        # A money amount after a 每X in the same clause is a price per X.
        prefix = _per_prefix_unit(text, number_start, max_gap=_PER_PREFIX_MONEY_GAP)
    if not prefix:
        return suffix_unit
    # 「每度 … 4.1007 元/度」 writes the denominator twice. The sentence already
    # states the rate, so the 每X restates it rather than adding a second /X.
    if suffix_unit.endswith("/" + prefix):
        return suffix_unit
    # A calendar word on both sides is a date, not a rate.
    if prefix in _CALENDAR_UNITS and suffix_unit in _CALENDAR_UNITS:
        return suffix_unit
    return f"{suffix_unit}/{prefix}" if suffix_unit else f"/{prefix}"


#: Classifiers that count abstract items rather than measure anything: a
#: category, a point in an argument, a market. Only consulted for numerals
#: written in Chinese -- the digit form is a figure and stays checked.
_RHETORICAL_CLASSIFIERS = frozenset({"個", "个", "項", "项", "件", "種", "种", "類", "类"})
_POINTING_BEFORE_RE = re.compile(r"(?:前|後|后|這|这|那|其中|最後|最后|另)$")


#: A ceiling or a floor the author chose, not a reading they took. The
#: evidence side has always treated "<0.01" this way -- a limit is not a
#: measurement -- and the claim side had no equivalent, so 「其餘七個品類沒有
#: 一個超過 15%」 was refused for stating a 15% the data never states. It does
#: not need to: the sentence asserts a bound, and the largest value in the
#: table it cites is 14.15%.
_CJK_BOUND_BEFORE_RE = re.compile(
    r"(?:不超過|未超過|沒有超過|沒超過|不高於|不低於|不多於|不少於|不足|不到|低於|少於|多於|高於|超過|至多|最多|至少|最少)"
    r"\s*(?:[約約莫大約]\s*)?$"
)
_CJK_BOUND_AFTER_RE = re.compile(r"^\s*(?:[^\s]{0,3}?)(?:以下|以上|以內|以内)")


def _is_bounded_claim_number(text: str, start: int, end: int) -> bool:
    """Is this figure a limit the sentence sets, rather than a value it reads?"""
    if _CJK_BOUND_BEFORE_RE.search(text[max(0, start - 6):start]):
        return True
    return bool(_CJK_BOUND_AFTER_RE.match(text[end:end + 6]))


#: NFKC folds the fullwidth comma to ASCII, which is right for every other
#: purpose and wrong for exactly one: the thousands-separator branch of the
#: number pattern then reads across it. 「跳升至 327，500-1,000 為 317」 states
#: two separately grounded figures either side of ordinary Chinese
#: punctuation, and came out as the single number 327,500 -- which no
#: evidence contains, because it does not exist. Fabricating a figure is a
#: worse failure than the mirror bug that suppressed one.
#:
#: Held apart through the fold, so the clause break stays a clause break.
#: Same length in, same length out: every offset below still points where it
#: did.
_FULLWIDTH_COMMA = "\uff0c"
_COMMA_SHIELD = "\u0001"


#: 只有一家, 並非只有一家, 不只一家 -- a limiting phrase in front of 一 plus a
#: classifier makes it "a single one", which the sentence is denying or
#: asserting as a whole rather than counting.
_LIMITING_PHRASE_RE = re.compile(
    r"(?:只有|僅有|仅有|不只|不止|不僅|不仅|並非|并非)\s*$"
)


#: A demonstrative in front of 一: 這一組, 那一批, 每一筆, 同一批, 另一組. In
#: every one of these the 一 points back at something already named, and the
#: counter after it belongs to the noun rather than to a count. 第一 is excluded
#: by the numeral pattern's own lookbehind; that lookbehind is fixed-width, so
#: the two-character 其中 and the rest are checked here instead.
_DETERMINER_RE = re.compile(r"(?:這|这|那|每|同|另|前|後|后)\s*$")

#: 是一座, 為一台: a copula in front of 一 and a classifier says what something
#: is, not how many of it there are -- the 一 is the article.
_COPULA_RE = re.compile(r"(?:是|為|为)\s*$")


_SUPERSCRIPT_TO_ASCII = str.maketrans(
    "⁺⁻⁰¹²³⁴⁵⁶⁷⁸⁹", "+-0123456789"
)

#: 1.17x10^-13 written with a times sign and a superscript exponent is the same
#: figure as 1.17E-13. NFKC would turn the superscript exponent into plain digits
#: ("10^-13" -> "10-13"), so the product form is rewritten to E notation first.
_SCI_PRODUCT_RE = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)[ 	]*[×xX][ 	]*10[ 	]*"
    r"(?:\^[ 	]*\(?([+\-−]?\d+)\)?|([⁺⁻]?[⁰¹²³⁴-⁹]+))"
)


def _sci_product_to_e(match: "re.Match[str]") -> str:
    exponent = match.group(2) or (match.group(3) or "").translate(_SUPERSCRIPT_TO_ASCII)
    return f"{match.group(1)}E{exponent.replace(chr(0x2212), '-')}"


def _normalize_for_numbers(text: str) -> str:
    shielded = _SCI_PRODUCT_RE.sub(_sci_product_to_e, text or "").replace(
        _FULLWIDTH_COMMA, _COMMA_SHIELD
    )
    return unicodedata.normalize("NFKC", shielded).replace(
        _COMMA_SHIELD, _FULLWIDTH_COMMA
    )


def _with_sign(text: str, start: int, number: str) -> str:
    """The number as written, carrying a minus that belongs to it.

    The bare-number pattern cannot take the sign itself: in 2026-08-25 the
    hyphen belongs to the date, and a pattern that swallowed it would read the
    month as -8. So the sign is read here, and only when what precedes it is
    not a digit — which is exactly the case a date is not.

    Without this a claim saying -0.378% and evidence saying -0.378% did not
    match: the claim side came through as 0.378 and the gate blocked a figure
    the evidence states. Reading the sign also makes the check stricter in the
    direction that matters — +0.378% must no longer match -0.378%.
    """
    if start == 0:
        return number
    sign = text[start - 1]
    if sign not in "-−–":
        return number
    # After a Latin letter the minus is a hyphen too: ResNet-50 and COVID-19
    # are names, and reading -50 out of one blocked a claim for a negative
    # figure nobody wrote.
    if start >= 2 and (text[start - 2].isdigit() or re.match(r"[A-Za-z]", text[start - 2])):
        return number
    return "-" + number

def claim_number_source_text(text: str, number: str, unit: str) -> str:
    """The words in the claim that produced this (number, unit), or "".

    FE used to refuse a claim with "Claim number '1'組 is not stated in the
    evidence" and leave the author to work out which characters it had read that
    from. When the number is written in digits the answer is obvious; when it
    comes from a Chinese numeral it is not, and the author's guess is what the
    repair depends on. Naming the span turns a search into a reading.
    """
    normalized = _normalize_for_numbers(text or "")
    for pattern, is_cjk in ((_BARE_NUMBER_RE, False), (_CJK_NUMBER_RE, True)):
        for m in pattern.finditer(normalized):
            raw = m.group(1)
            if is_cjk:
                value = _cjk_numeral_value(raw)
                if value is None or f"{value:g}" != str(number):
                    continue
            elif raw.lstrip("~").replace(",", "") != str(number).replace(",", ""):
                continue
            found_unit = _unit_after(normalized, m.end(1))
            if unit and found_unit and found_unit != unit:
                continue
            start = max(0, m.start(1) - 6)
            end = min(len(normalized), m.end(1) + len(found_unit) + 6)
            return normalized[start:end].strip()
    return ""


#: A decimal comma no English number can be: "24,2 t", "37,1 t". Thousands
#: groups always have three digits.
_DECIMAL_COMMA_RE = re.compile(r"(?<![\d.,])\d+,\d{1,2}(?![\d,])")
#: A number that can only be English: comma-grouped thousands, or a decimal
#: point with one or two places.
_ENGLISH_NUMBER_RE = re.compile(r"(?<![\d.,])(?:\d{1,3}(?:,\d{3})+|\d+\.\d{1,2})(?![\d,.])")
_DOT_THOUSANDS_RE = re.compile(r"(?<![\d.,])\d{1,3}(?:\.\d{3})+(?:,\d+)?(?![\d.])")


def _decimal_comma_to_point(text: str) -> str:
    """Rewrite continental notation — 200.000 km, 24,2 t — as 200000 and 24.2.

    Only a text that commits to the notation is rewritten: it must hold a
    number that can only be a decimal comma and none that can only be English.
    A German VDI factsheet stating "24,2 t CO2äq" and "90.000 km" was read as
    242 and 90.0, so a report restating its 90,000 km break-even could not
    cite it without printing "90.000" to readers who take it for ninety.
    """
    if not _DECIMAL_COMMA_RE.search(text) or _ENGLISH_NUMBER_RE.search(text):
        return text
    text = _DOT_THOUSANDS_RE.sub(lambda match: match.group(0).replace(".", ""), text)
    return _DECIMAL_COMMA_RE.sub(lambda match: match.group(0).replace(",", "."), text)


#: Two figures joined by a multiplication sign: 7×24, 7x24, 7 * 24, 1920×1080.
#: Written with a Latin x, the x was read as the first number's unit and the
#: lookbehind that keeps "A4" from yielding a 4 then hid the second number, so
#: a source saying the desk is "staffed 7x24" stated a 7 and nothing else, and
#: the claim restating it as 7×24 was blocked for a 24 "not stated in the
#: evidence". Every spelling is folded to one before numbers are read, one
#: character for one, so a span still points into the caller's text
#: (check-draft reads each figure of a page by its span).
_PRODUCT_SIGN_RE = re.compile(r"\b(\d+)(\s*)[xX×*＊](\s*)(\d+)\b")


def _extract_numbers_with_unit(text: str) -> list[tuple[str, str]]:
    """Return list of (number_str, unit_str) from text."""
    return [(number, unit) for number, unit, _start, _end in numbers_with_spans(text)[1]]


#: 「圖 2」, 「表 1」, 「圖 2-1」, 「Figure 3」, 「Table 2a」 name a figure or table.
#: The number is a label the renderer assigns, not a quantity the evidence has
#: to state, so FE must not ask for it.
_FIGURE_LABEL_RE = re.compile(
    r"(?:圖表|圖|图|表|Figure|Fig\.?|Table)\s*\d+(?:[-–.]\d+)*[a-z]?(?![\d%])",
    re.IGNORECASE,
)

# A calendar date is one fact, not two or three figures: 「12/4 講者講…」 is
# supported by evidence (or the evidence's own file name or citation title,
# 「2026-12-04_完整逐字稿.md」) that states the same day in any spelling. A date
# nothing states is still read as figures, so a made-up date is still caught.
# The month and day are restricted so that 24/7 stays two figures.
_DATE_RE = re.compile(
    r"(?<!\d)(?:\d{4}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01])"
    r"|(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])"
    r"|(?:\d{4}\s*年\s*)?(?:0?[1-9]|1[0-2])\s*月\s*(?:0?[1-9]|[12]\d|3[01])\s*[日號号])(?!\d)"
)
_FRACTION_CONTEXT_BEFORE_RE = re.compile(
    r"(?:比例|比率|比值|分數|占比|佔比|fraction|ratio|proportion)\s*(?:為|为|是|達|达|約|约|=|:|：|is|of|about|approximately|\s)*$",
    re.I,
)
_FRACTION_CONTEXT_AFTER_RE = re.compile(
    r"\s*(?:(?:的\s*)?(?:比例|比率|比值|分數|占比|佔比)|(?:杯|公斤|公克|公升|克|毫升|份)|(?:of|fraction|ratio|proportion)\b)",
    re.I,
)


def _date_span(text: str, match: "re.Match[str]") -> bool:
    """Keep slash fractions checkable when surrounding words identify them."""
    value = match.group()
    if value.count("/") != 1:
        return True
    before, after = text[max(0, match.start() - 40):match.start()], text[match.end():match.end() + 30]
    return not (_FRACTION_CONTEXT_BEFORE_RE.search(before) or _FRACTION_CONTEXT_AFTER_RE.match(after))


def date_spans(text: str) -> list[tuple[int, int, tuple[int | None, int, int]]]:
    """(start, end, (year or None, month, day)) of each calendar date in ``text``."""
    found = []
    for match in _DATE_RE.finditer(text):
        if not _date_span(text, match):
            continue
        parts = [int(part) for part in re.findall(r"\d+", match.group())]
        year, month, day = (parts if len(parts) == 3 else [None, *parts])
        found.append((match.start(), match.end(), (year, month, day)))
    return found


def states_date(text: str, date: tuple[int | None, int, int]) -> bool:
    """Does ``text`` state this day, in any of the spellings date_spans reads?"""
    year, month, day = date
    return any(
        (other[1], other[2]) == (month, day) and (year is None or other[0] in (None, year))
        for _start, _end, other in date_spans(_normalize_for_numbers(text or ""))
    )


def _in_range_or_bound(text: str, start: int, end: int) -> bool:
    """Whether a checked figure is part of a range or a stated limit."""
    if any(match.start() <= start < match.end() for match in _PROSE_RANGE_RE.finditer(text)):
        return True
    before = text[max(0, start - 30):start]
    after = text[end:end + 20]
    return bool(
        _is_bounded_claim_number(text, start, end)
        or re.search(r"(?:小於|小于|大於|大于|不大於|不大于|at most|at least|less than|more than)\s*$", before, re.I)
        or re.match(r"\s*(?:%|[a-zA-Z]+)?\s*(?:or less|or more)", after, re.I)
    )


def numbers_with_spans(text: str) -> tuple[str, list[tuple[str, str, int, int]]]:
    """The text as the number reader sees it, and (number, unit, start, end) in it.

    The offsets index the returned text, not the input: NFKC and the decimal
    comma rewrite both change lengths. ``check-draft`` needs to know where in a
    page a figure sits so it can read the words around it; FE needs only the
    figures, and reads them through ``_extract_numbers_with_unit``.
    """
    results = []
    normalized = _decimal_comma_to_point(_normalize_for_numbers(text))
    normalized = _PRODUCT_SIGN_RE.sub(r"\1\2×\3\4", normalized)
    labels = [m.span() for m in _FIGURE_LABEL_RE.finditer(normalized)]

    def _in_label(start: int) -> bool:
        return any(a <= start < b for a, b in labels)

    for m in _BARE_NUMBER_RE.finditer(normalized):
        if _in_label(m.start(1)):
            continue
        suffix = _unit_after(normalized, m.end())
        unit = _combined_unit(normalized, m.start(1), suffix)
        # "標價 $71.99" states a currency the same way "71.99 美元" does; only
        # the side it is written on differs. In "$0.100 per watt" it is the
        # numerator of the rate.
        if _is_bounded_claim_number(normalized, m.start(1), m.end(1)):
            continue
        if not unit or unit.startswith("/"):
            unit = _currency_before(normalized, m.start(1)) + unit
        results.append((
            _with_sign(normalized, m.start(1), m.group(1).lstrip("~")),
            unit,
            m.start(1),
            m.end(1),
        ))
    for m in _CJK_NUMBER_RE.finditer(normalized):
        if _in_label(m.start(1)) or re.search(r"(?:圖|图|表)\s*$", normalized[max(0, m.start(1) - 3):m.start(1)]):
            continue
        value = _cjk_numeral_value(m.group(1))
        if value is None:
            continue
        # 「幾十年」「數百家」「三十多年」「十餘次」 are approximations, not the
        # figures 10, 100, 30 and 10; read as those, 「過去幾十年」 was looked up
        # as 10 年 (37-23).
        if (
            normalized[max(0, m.start(1) - 1):m.start(1)] in _APPROXIMATE_BEFORE
            or normalized[m.end(1):m.end(1) + 1] in _APPROXIMATE_AFTER
        ):
            continue
        suffix = _unit_after(normalized, m.end(1))
        # A lone 一/兩/三 with no unit after it is almost always a word, not a
        # count: 兩者, 三欄, 一致, 一般, 十分. Read as quantities they became
        # claim numbers 2, 3 and 1 that no evidence states, and the gate blocked
        # sentences whose arithmetic was never in question. The same character
        # in front of a unit — 三筆, 兩年 — still counts, because that is where
        # the notation actually appears.
        if len(m.group(1)) == 1 and not suffix:
            continue
        # 「這一組的單筆平均是 2.14 個百分點」 says *this* group, not one group.
        # Read as the quantity 1 it became a claim number that no evidence could
        # state, and FE blocked three claims whose figures — 2.14, 56.6, 83 —
        # were every one of them stated correctly. 一 with nothing in front of
        # it, 一家廠商佔 92 筆, still counts.
        if m.group(1) == "一" and _DETERMINER_RE.search(
            normalized[max(0, m.start(1) - 2):m.start(1)]
        ):
            continue
        # 「DJI 一家就佔 92 筆」 says DJI *alone*, not one company: 一 followed
        # by a counter and then 就/獨/便 is a quantifier idiom, and reading it
        # as the quantity 1 blocked a sentence whose only figure was the 92.
        if m.group(1) == "一" and normalized[m.end(1) + 1:m.end(1) + 2] in ("就", "獨", "便"):
            continue
        # 「核心是一座 20 呎貨櫃改裝的分級站」 is "a 20-foot container station":
        # the figure the sentence reports is the 20, and read as 1 座 the 一 met
        # the evidence's 「一條輸送線」 as a unit conflict. Both marks are needed,
        # because this text may be the evidence: 「硬體為一張 NVIDIA 顯示卡」 is
        # what a claim of 「只用一張」 cites for its one card. 是三座 and 是 3 座
        # still count.
        if (
            m.group(1) == "一"
            and suffix in _NOUN_CLASSIFIERS
            and _COPULA_RE.search(normalized[max(0, m.start(1) - 2):m.start(1)])
            and re.match(rf"\s*{re.escape(suffix)}\s*\d", normalized[m.end(1):])
        ):
            continue
        # 「低分並非只有一家」 means "not just one brand", and 家 counts real
        # companies elsewhere ("五家廠商"), so the classifier cannot be
        # carved out wholesale. What marks the idiom is the limiting phrase
        # in front of it. 超過一家 is a genuine bound and is already handled
        # as one.
        if m.group(1) == "一" and _LIMITING_PHRASE_RE.search(
            normalized[max(0, m.start(1) - 4):m.start(1)]
        ):
            continue
        # 「自成一個次市場」, 「其餘七個品類」, 「受三項資料限制」. A Chinese
        # numeral in front of a generic classifier is counting the prose --
        # an indefinite article, or the items in the list that follows -- not
        # reading a figure off the data. Seven of the sixteen findings in an
        # acceptance run were this, every one of them wrong, and the author's
        # only way past was to rewrite good Chinese into stilted Chinese with
        # the numbers taken out. A measured quantity in this register is
        # written in digits, and 「6 個價格帶」 is still checked; so is 三筆,
        # 兩年, 五家 and 三個月, whose classifiers name real things.
        if suffix in _RHETORICAL_CLASSIFIERS:
            continue
        # 「前四組」, 「最後兩組」, 「其中三筆」 point at items of the table the
        # sentence is reading: positions in a list, not a count it reports.
        if _POINTING_BEFORE_RE.search(normalized[max(0, m.start(1) - 2):m.start(1)]):
            continue
        if _is_bounded_claim_number(normalized, m.start(1), m.end(1)):
            continue
        results.append((
            f"{value:g}",
            _combined_unit(normalized, m.start(1), suffix),
            m.start(1),
            m.end(1),
        ))
    return normalized, results


_BOUND_PREFIX_RE = re.compile(r"^(<=|>=|<|>|≤|≥|≦|≧)\s*")


#: A currency written in front of the amount, which is how every price column
#: in a real export is written. The row parser fed each cell to the number
#: parser as-is, "$71.99" failed to parse, and the cell was dropped — so for a
#: catalogue of 544 priced products, *every price in the file* was invisible
#: to the gate. A claim stating a price it had read correctly was refused with
#: "evidence states: 4.1", the rating being the only cell that had parsed.
#:
#: Same treatment ``~`` and the bound prefixes already get: strip the marker,
#: keep the number, and keep what the marker said — here the currency, which
#: is a unit and belongs in the unit comparison.
_CURRENCY_PREFIX_RE = re.compile(
    r"^\s*(?:(US|NT|HK|AU|CA|SG|RMB)\s*)?([$€£¥₩])\s*",
    re.IGNORECASE,
)

_SYMBOL_CURRENCY = {"$": "usd", "€": "eur", "£": "gbp", "¥": "jpy", "₩": "krw"}
_PREFIXED_CURRENCY = {
    "us": "usd", "nt": "twd", "hk": "hkd",
    "au": "aud", "ca": "cad", "sg": "sgd", "rmb": "cny",
}


def _strip_currency(text: str) -> tuple[str, str]:
    """Split "US$71.99" into ("71.99", "usd"); pass anything else through.

    An unprefixed "$" is read as USD. That is a guess, and a narrow one: it is
    only ever used as the evidence side of a unit comparison, where the
    alternative was no unit at all and therefore no number at all.
    """
    match = _CURRENCY_PREFIX_RE.match(text or "")
    if not match:
        return text, ""
    prefix, symbol = (match.group(1) or "").casefold(), match.group(2)
    unit = _PREFIXED_CURRENCY.get(prefix) or _SYMBOL_CURRENCY.get(symbol, "")
    return text[match.end():].strip(), unit


_TRAILING_CURRENCY_RE = re.compile(
    r"(?:(US|NT|HK|AU|CA|SG|RMB)\s*)?([$€£¥₩])\s*$", re.IGNORECASE
)


def _currency_before(text: str, position: int) -> str:
    """The currency written immediately in front of a number in prose."""
    match = _TRAILING_CURRENCY_RE.search(text[max(0, position - 5):position])
    if not match:
        return ""
    prefix = (match.group(1) or "").casefold()
    return _PREFIXED_CURRENCY.get(prefix) or _SYMBOL_CURRENCY.get(match.group(2), "")


#: Units a column header states as a suffix rather than in brackets. A real
#: CSV is written by whoever exported it, and "recovery_rate_pct" is at least
#: as common as "recovery rate (%)". Only tokens that name a unit are here:
#: "rate", "count" and "value" are deliberately absent, because a column
#: called recovery_rate states no unit and inventing one for it would let a
#: claim in any unit match it.
_HEADER_UNIT_SUFFIXES = frozenset({
    "pct", "percent", "percentage", "ppm", "ppb",
    "usd", "eur", "gbp", "jpy", "cny", "rmb", "twd", "ntd", "krw",
    "kg", "g", "mg", "t", "ton", "tons", "tonne", "tonnes", "lb", "lbs",
    "km", "m", "cm", "mm", "nm", "mi", "ft", "in",
    "s", "sec", "secs", "second", "seconds", "min", "mins", "minute", "minutes",
    "h", "hr", "hrs", "hour", "hours", "day", "days", "week", "weeks",
    "month", "months", "year", "years", "yr", "yrs",
    "v", "mv", "kv", "a", "ma", "w", "kw", "mw", "gw", "kwh", "mwh",
    "j", "kj", "mj", "gj", "pa", "kpa", "mpa", "bar", "psi",
    "c", "f", "k", "deg", "degc", "degf", "celsius", "fahrenheit",
    "rpm", "hz", "khz", "mhz", "ghz", "db", "l", "ml", "gal",
    "°c", "°f", "℃", "℉",
    "噸", "公噸", "公斤", "公克", "克", "毫克", "公里", "公尺", "公分", "毫米",
    "元", "美元", "度", "座", "家", "件", "次", "人", "年", "月", "日",
    "小時", "分鐘", "秒", "百分比",
})

#: A bracketed unit, in either width. The halfwidth-only pattern this replaces
#: is why a Chinese export headed "價格（USD/噸）" reported no unit at all: the
#: brackets a Chinese keyboard produces are U+FF08/U+FF09, and the check for
#: "(" never saw them. Square brackets are the other common convention.
_HEADER_BRACKET_RE = re.compile(r"[(（\[［]([^)）\]］]{1,24})[)）\]］]")

#: How a header separates its unit suffix from its name.
_HEADER_SUFFIX_SPLIT_RE = re.compile(r"[\s_\-.,、/]+")


def _unit_from_header(header: str) -> str:
    """The unit a column header states, or "" when it states none.

    A unit used to be read only from a halfwidth parenthetical or a bare "%".
    Everything else came back unitless, and because an unstated unit is
    compared as unknown, a claim in any unit matched such a column — while a
    claim naming the right unit against a column that *did* state one failed
    for saying more than the header did. Both directions were wrong, and the
    common shapes (snake_case suffixes, fullwidth brackets) fell in the gap.

    The bracketed form is taken verbatim rather than through unit_signature:
    that function builds a grouping key for charts and folds "°C" to "degc",
    which no claim ever writes, so "48.6 °C" failed to match the column
    holding it.
    """
    text = str(header or "").strip()
    if not text:
        return ""

    bracketed = _HEADER_BRACKET_RE.findall(text)
    if bracketed:
        return bracketed[-1].strip()

    if "%" in text or "％" in text:
        return "%"

    # A trailing token, but only when the header has more than one: a column
    # simply called "kg" is a unit; a column called "hours" is the reading
    # itself, and either way naming it costs nothing. A single-token header
    # that is not in the vocabulary states no unit.
    tokens = [token for token in _HEADER_SUFFIX_SPLIT_RE.split(text) if token]
    if tokens and tokens[-1].casefold() in _HEADER_UNIT_SUFFIXES:
        return tokens[-1]
    return ""


def _row_numbers_with_unit(content: str) -> tuple[list, list, list] | None:
    """Number/unit pairs from a serialized table row: (measured, bounded, labels).

    A CSV row keeps its units in the column names and its numbers in the
    cells — `{"Efficiency (%)": "88.4"}`. The text extractor needs the unit
    written next to the number, so it found nothing at all in a row of
    measurements, and every honest claim citing one was blocked with
    "evidence has: (none)" while the row plainly held the figure.

    Bounded cells come back separately. "<0.01" is a detection limit, not a
    reading, and must not satisfy a claim stating 0.01 as measured.

    So do the figures of a text cell. 「判讀一片 60 片電池模組時間」 labels
    what the row measured; its 60 is the row's wording, not a reading.

    None when the content is not a serialized row, so prose evidence keeps
    its existing behaviour.
    """
    try:
        record = json.loads(content)
    except (ValueError, TypeError):
        return None
    if not isinstance(record, dict):
        return None

    measured: list[tuple[str, str, str]] = []
    bounded: list[tuple[str, str, str]] = []
    labels: list[tuple[str, str]] = []
    for key, value in record.items():
        unit = _unit_from_header(str(key))
        text = unicodedata.normalize("NFKC", str(value)).strip()
        bound = _BOUND_PREFIX_RE.match(text)
        if bound:
            text = text[bound.end():].strip()
        text, currency = _strip_currency(text)
        # The header wins when it states a unit: "price (USD)" is what the
        # exporter meant, and a stray symbol in one cell should not override
        # it. Where the header says nothing, the symbol is all there is.
        unit = unit or currency
        text = text.rstrip("%")
        if not text:
            continue
        try:
            _normalize_number_str(text)
        except ValueError:
            if not bound:
                labels.extend(_extract_numbers_with_unit(str(value)))
            continue
        if bound:
            bounded.append((text, unit, f"{bound.group(1)}{text}"))
        else:
            measured.append((text, unit, str(key)))
    return measured, bounded, labels


def _normalize_number_str(s: str) -> float:
    """Parse a number string to float, stripping commas and ~ prefix.

    Scientific notation is float's own syntax. The exponent used to be
    rewritten on its own first — float("E-01") — which raised for every such
    number, so a figure the Taiwan carbon-footprint database prints as
    "6.058E-01" could never support a claim stating 0.6058, although both
    extractors read the notation.
    """
    # Strip commas (thousands separator) and ~ prefix (evidence "approximately" marker)
    # e.g. "~451,947" → "451947", "9,696" → "9696"
    return float(s.lstrip('~').replace(',', ''))


def _value_tolerance(value: float) -> float:
    """1% of the figure, plus float slack that cannot swallow a small figure.

    A flat 1e-9 of slack made every reading below 1e-9 equal to every other:
    a claim of 1.17E-12 matched evidence of 1.17E-13.
    """
    return abs(value * 0.01) + min(1e-9, abs(value) * 1e-6)


def _rounds_to(claim_num: str, evidence_num: str) -> bool:
    """Is the claim the evidence figure, or that figure rounded to the claim's last digit?

    24.79 is within 1% of 24.97 and is a typing error, not a rounding.
    """
    bare = claim_num.lstrip("~").replace(",", "")
    exponent = re.search(r"[eE]([+-]?\d+)$", bare)
    zeros = 0 if "." in bare or exponent else len(bare) - len(bare.rstrip("0"))
    step = 10.0 ** (zeros - _decimal_places(claim_num) + (int(exponent.group(1)) if exponent else 0))
    value = _normalize_number_str(claim_num)
    return abs(value - _normalize_number_str(evidence_num)) <= 0.5 * step + abs(value) * 1e-9


def _same_value(claim_val: float, evidence_num: str) -> bool:
    """Is this evidence number the same quantity the claim states?"""
    try:
        return abs(claim_val - _normalize_number_str(evidence_num)) <= _value_tolerance(claim_val)
    except ValueError:
        return False


def _decimal_places(num_str: str) -> int:
    """Count the decimal places a number string explicitly states."""
    s = num_str.lstrip("~").replace(",", "")
    mantissa = re.split(r"[eE]", s, maxsplit=1)[0]
    return len(mantissa.split(".", 1)[1]) if "." in mantissa else 0


_UNIT_ALIASES = {
    "percent": "%",
    "pct": "%",
    "percentage": "%",
    "tonne": "t",
    "tonnes": "t",
    "kilometer": "km",
    "kilometers": "km",
    "kilometre": "km",
    "kilometres": "km",
    "kilometern": "km",
    "ton": "t",
    "tons": "t",
    "噸": "t",
    "公噸": "t",
    "克": "g", "公克": "g", "毫克": "mg",
    "公斤": "kg", "千克": "kg",
    "毫升": "ml", "公升": "l", "升": "l",
    "公里": "km", "釐米": "cm",
    "千瓦": "kw", "兆瓦": "mw", "赫茲": "hz", "赫兹": "hz",
    "美元": "usd",
    "美金": "usd",
    "新臺幣": "twd",
    "新台幣": "twd",
    "人民幣": "cny",
    "人民币": "cny",
    "\u516c\u5206": "cm",
    "\u5398\u7c73": "cm",
    "\u6beb\u7c73": "mm",
    "\u516c\u5398": "mm",
    "\u516c\u5c3a": "m",
    "\u7c73": "m",
    "\u4f0f\u7279": "v",
    "\u5b89\u57f9": "a",
    "\u74e6": "w", "watt": "w", "watts": "w",
    "\u6b50\u59c6": "ohm",
    "\u6b27\u59c6": "ohm",
    "\u79d2": "s",
    "\u5206\u9418": "min",
    "\u5206\u949f": "min",
    "\u5c0f\u6642": "h",
    "\u5c0f\u65f6": "h",
    # Durations, spelled in Chinese in the prose and in English in the column
    # header: a claim of 「12 個月」 against lookback_months = 12 is the same
    # quantity, and was refused as a different unit.
    "hour": "h", "hours": "h", "hr": "h", "hrs": "h",
    "minute": "min", "minutes": "min", "mins": "min",
    "sec": "s", "secs": "s", "second": "s", "seconds": "s",
    "個月": "month", "个月": "month", "months": "month",
    "年": "year", "years": "year", "yr": "year", "yrs": "year",
    "天": "day", "日": "day", "days": "day",
    "週": "week", "周": "week", "weeks": "week",
    "\u767e\u5206\u6bd4": "%",
    "\uff05": "%",
    # Currency, written as a symbol on one side and a word on the other. A
    # price column holding "$71.99" and a claim written "71.99 \u7f8e\u5143" state the
    # same unit; without these they were two different units and the claim was
    # refused.
    "$": "usd",
    "us$": "usd",
    "nt$": "twd",
    "hk$": "hkd",
    "\u20ac": "eur",
    "\u00a3": "gbp",
    "\u00a5": "jpy",
    "\u20a9": "krw",
    "\u6b50\u5143": "eur",
    "\u6b27\u5143": "eur",
    "\u65e5\u5713": "jpy",
    "\u65e5\u5143": "jpy",
    "\u6e2f\u5e63": "hkd",
    "\u6e2f\u5e01": "hkd",
    # Generic counters. 個, 組, 項, 筆 and 種 state that something was
    # counted and nothing else — there is no dimension in them to disagree
    # about. Held apart, a report describing the tool's own six-row table as
    # 「六個價格帶」 was refused because the table calls them 「6組」: the value is
    # right, the claim is true, and the author is being required to adopt the
    # pipeline's measure word to describe the pipeline's own output. A reading
    # in 座 still does not support a claim in 公噸.
    "個": "count", "个": "count",
    "組": "count", "组": "count",
    "項": "count", "项": "count",
    "筆": "count", "笔": "count",
    "種": "count", "种": "count",
    # The same counters in the evidence's language: a test log that prints
    # "131 checks" and "34812 poses" supports a claim written 131 項 and
    # 34,812 個姿態 - nothing but the measure word differs.
    "check": "count", "checks": "count", "test": "count", "tests": "count",
    "pose": "count", "poses": "count", "item": "count", "items": "count",
    # An angle printed "41.752 deg" and written 41.752 degrees-sign.
    "deg": "°", "degree": "°", "degrees": "°", "度": "°",
}


def _singular_unit(unit: str) -> str:
    if unit.endswith("s") and len(unit) > 1:
        return unit[:-1]
    return unit


def _normalize_unit(unit: str) -> str:
    """A comparison key for a unit, per slash-separated component.

    Aliasing the whole string only ever matched a compound to itself, so a
    column headed "價格（USD/噸）" and a claim written "8,259 美元/噸" were held
    to be different units — the same figure, in the same unit, spelled by two
    people. Each side of the slash is aliased on its own so the two agree.
    """
    normalized = unicodedata.normalize("NFKC", unit or "").strip().casefold()
    normalized = normalized.replace(" ", "")
    if normalized in _UNIT_ALIASES:
        return _UNIT_ALIASES[normalized]
    # A column headed "(g CO2e/kWh)" states g/kWh of CO2e; the gas is folded
    # out of each component the way the prose extractor reads past it.
    parts = [_SPECIES_IN_UNIT_RE.sub(r"\1", part) for part in normalized.split("/")]
    if "/" in normalized:
        return "/".join(_UNIT_ALIASES.get(part, part) for part in parts)
    return _UNIT_ALIASES.get(parts[0], parts[0])


def _per_prefix_restated(claim_unit: str, evidence_unit: str, evidence_content: str) -> bool:
    """A 「每X」 the claim moved next to a number the evidence also frames per X.

    「每月依過去報酬排序，買進前 20%」 states 20% in its own clause, so the
    evidence reads 20%; the claim 「每月買進前 20%」 joins the two and reads
    20%/月. The rate the gate guards against — 每噸 500 美元 against a total of
    500 美元 — still fails: there the evidence never says 每噸.
    """
    base, sep, per = (claim_unit or "").rpartition("/")
    if not sep or not per:
        return False
    return _units_match(base, evidence_unit) and f"每{per}" in re.sub(r"\s+", "", evidence_content or "")


def _units_match(claim_unit: str, evidence_unit: str) -> bool:
    """Do these two units agree, treating an unstated unit as unknown?

    An unstated unit is not a unit named "" that differs from every other; it
    is the absence of information. "2025-06" states no unit and a claim citing
    it says "2025 年 6 月", and refusing that pairing blocked correct claims
    about dates, versions, and anything else written without one. Where both
    sides do state a unit, the comparison is as strict as it ever was — a
    reading in 座 does not support a claim in 公噸.
    """
    claim_norm = _normalize_unit(claim_unit)
    evidence_norm = _normalize_unit(evidence_unit)
    if not claim_norm or not evidence_norm:
        return True
    if claim_norm == evidence_norm or _singular_unit(claim_norm) == _singular_unit(evidence_norm):
        return True
    # The same unknown one level down: 「每小時 20 片」 states the hour and not
    # what was counted, since no unit list holds 片. Against "20 modules/h" the
    # denominators are what both sides state, and they agree.
    claim_top, claim_slash, claim_per = claim_norm.partition("/")
    evidence_top, evidence_slash, evidence_per = evidence_norm.partition("/")
    if claim_slash and evidence_slash and not (claim_top and evidence_top):
        return _singular_unit(claim_per) == _singular_unit(evidence_per)
    return False


def _cjk_chars(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text or "")
    return re.findall(r"[\u3400-\u9fff]", normalized)


def _cjk_bigrams(chars: list[str]) -> set[str]:
    return {
        "".join(chars[index:index + 2])
        for index in range(max(0, len(chars) - 1))
    }


def _check_term_overlap(
    claim_text: str,
    evidence_content: str,
    source_role: str,
    *,
    cross_language: bool = False,
    row_shaped: bool = False,
) -> list[str]:
    """English key-term coverage of the claim against evidence content.

    With ``cross_language=True`` the same check runs for a non-CJK claim that
    cites CJK-heavy evidence: bilingual evidence rows can still satisfy it via
    their embedded English terms, but a claim sharing no vocabulary with its
    citation is reported instead of silently passing.
    """
    term_re = re.compile(r"\b[a-zA-Z]{5,}\b")
    claim_terms = term_re.findall(claim_text.lower())
    stopwords = {
        "should", "would", "could", "might", "must", "shall", "which",
        "where", "when", "while", "there", "their", "these", "those",
        "however", "therefore", "because", "result", "results", "study",
        "analysis", "method", "methods", "paper", "research", "report",
    }
    key_terms = [t for t in claim_terms if t not in stopwords]
    if not key_terms:
        return []
    evidence_lower = evidence_content.lower()
    matched = sum(1 for t in key_terms if t in evidence_lower)
    coverage = matched / len(key_terms)
    # Use lower threshold for code evidence (code vocab ≠ academic vocab).
    # A data row is the same case and worse: its whole vocabulary is its
    # column headers, so "effectiveness reached 83.1% at the highest flow
    # rate" was failed for "reached" and "highest" — narrative words no row
    # can contain. The numbers in such a claim are checked separately, and
    # against the row's own header/value pairs.
    threshold = 0.20 if (source_role == "code_artifact" or row_shaped) else 0.40
    if coverage >= threshold:
        return []
    missing = [t for t in key_terms if t not in evidence_lower]
    label = (
        "Cross-language claim terms not in evidence"
        if cross_language
        else "Claim key terms not in evidence"
    )
    return [
        f"{label} ({coverage:.0%} coverage, "
        f"threshold={threshold:.0%}): {', '.join(missing[:5])}"
    ]


def _check_cjk_overlap(
    claim_text: str,
    evidence_content: str,
    *,
    row_shaped: bool = False,
) -> list[str]:
    claim_chars = _cjk_chars(claim_text)
    evidence_chars = _cjk_chars(evidence_content)
    if len(claim_chars) < 4 or len(evidence_chars) < 4:
        return []

    claim_grams = _cjk_bigrams(claim_chars)
    evidence_grams = _cjk_bigrams(evidence_chars)
    if not claim_grams:
        return []

    matched = claim_grams & evidence_grams
    coverage = len(matched) / len(claim_grams)
    # The English branch already lowers its floor for a data row, on the
    # grounds that a row's whole vocabulary is its column headers. A derived
    # statistic is the same case one step further out: its wording is
    # generated from column names, so a claim written in a person's words
    # shares almost no bigrams with it — "本樣本共收錄 544 筆商品" against
    # "本檔共 544 筆資料列" is the same fact and 0% overlap. What is
    # substantive for this evidence is the numeric check, and that one is
    # strict.
    threshold = 0.10 if row_shaped else 0.25
    if coverage >= threshold:
        return []

    missing = sorted(claim_grams - evidence_grams)
    return [
        "Chinese claim terms not in evidence "
        f"({coverage:.0%} bigram coverage, threshold={threshold:.0%}): "
        + ", ".join(missing[:5])
    ]


#: A quotation, in the marks each language actually uses. The scanner looked
#: for ASCII double quotes only, so a Chinese claim quoting its source was
#: never checked against it: 報告指出「結構化流程無法縮短處理時間」 — a quote
#: that inverts what the evidence says — passed, while its English twin was
#: caught verbatim. Fabricated quotation is the thing this gate exists for,
#: and it was unguarded in the language the tool is mostly used in.
#:
#: The four-character floor is the English rule's own, kept rather than
#: lowered: Chinese uses 「」 for emphasis as well as quotation, and a two- or
#: three-character 「重要」 is a writer stressing a term, not citing one.
#: 「」 is deliberately absent. In Chinese it marks emphasis and scare-quotes at
#: least as often as quotation -- 「應讀成『只有原廠周邊會掛品牌』」 was refused for
#: not reproducing verbatim a phrase the author had flagged as their own reading.
#: 『』 is the form that means quotation when 「」 does not, and a real citation in
#: Chinese technical prose is introduced by a reporting verb, which is handled
#: below.
_QUOTED_PHRASE_RE = re.compile(
    r'"([^"]{4,200})"'
    r"|『([^』]{4,200})』"
    r"|“([^”]{4,200})”"
)

#: 「」 still means quotation after a reporting verb: 評論寫道「…」. Only then.
_REPORTED_SPEECH_RE = re.compile(
    r"(?:說|說道|寫道|表示|指出|稱|提到|引述|原文|回覆|評論|留言|批評|抱怨)"
    r"\s*[:：]?\s*「([^」]{4,200})」"
)

_QUESTION_SPEAKER_RE = re.compile(r"^\s*(問|answer|question|q|a)\s*[:：.]\s*", re.IGNORECASE)
_ASSERTION_END_RE = re.compile(r"[。．.!！;；]")


def _is_heading_only(evidence: dict) -> bool:
    """True when the evidence is a heading, which asserts nothing.

    A heading names a section; it does not say anything that could be true or
    false. Term overlap let one ground the claim that restated it — and in
    Chinese, where a heading has no spaces, "板式熱交換器有效度量測" contains
    every key term of "本實驗量測板式熱交換器的有效度。", so coverage reached
    100% and a label certified the claim. The English heading beside it was
    refused, but only by the accident of its terms not matching.

    Same shape as a question standing alone, and refused for the same reason.

    Decided on the parser's own block type rather than on how the text looks.
    A marker test was written first and refused "3. 79.3% 為第三次試驗的有效度"
    — a numbered line that states a measurement, which is how notes are kept.
    Refusing a sound claim is worse than the gap this closes, and the parser
    already knows the answer without guessing.
    """
    return str(evidence.get("block_type", "")) == "heading"


#: A claim that reports the question rather than answering it: 「研究問題是…是否…」,
#: "the review asks whether…". A question is evidence of what was asked.
_QUESTION_FRAMING_RE = re.compile(
    r"研究問題|問題是|要回答|探討.{0,20}是否|\bwhether\b|\bquestions? (?:is|was|asks?)\b|\basks? (?:whether|which|how|what|why)\b",
    re.IGNORECASE,
)


def _is_question_only(text: str) -> bool:
    """True when the text asks something and asserts nothing.

    An interview transcript, a FAQ or minutes with a Q&A section put
    questions in the ledger alongside answers, and term overlap let one
    ground the very claim it was asking about: "問：目前最花時間的環節是
    什麼？" grounded "退款是目前最花時間的環節。" The evidence posed the
    question; the answer came from nowhere.

    A line that also asserts something is left alone — only a bare question
    is refused.
    """
    stripped = _QUESTION_SPEAKER_RE.sub("", (text or "").strip()).strip()
    if not stripped.endswith(("?", "？")):
        return False
    return not _ASSERTION_END_RE.search(stripped[:-1])


#: Block types that are one record out of a table. A derived statistic is
#: deliberately not one of them: it is a statement about a whole selection of
#: rows, and the single-row rules below must not apply to it.
_RAW_ROW_BLOCK_TYPES = frozenset({"csv_row", "table_row", "data_row"})

#: Words by which a claim says it is talking about the whole dataset rather
#: than about one record.
#:
#: The failure this closes: the claim "本樣本共收錄 544 筆商品" was certified
#: by the row {"asin": "B0EXAMPLE1", "review_count": 544, "rating": 4.3} —
#: one product that happens to have 544 reviews. Nothing in that row says
#: anything about how many products there are. The check was comparing digit
#: strings, and 544 == 544.
#:
#: A single row cannot ground a statement about the sample, whatever digits it
#: contains. The repair is not to refuse the sentence but to send it to the
#: evidence that does answer it — the derived statistics built from the same
#: rows at prepare time.
_DATASET_SCOPE_RE = re.compile(
    r"樣本|母體|母体|全體|全体|全部|所有|整體|整体|總共|总共|共計|共计|合計|合计"
    r"|總計|总计|全檔|全档|平均|中位數|中位数|佔比|占比|分布|分佈|各類|各类"
    r"|\ball\b|\bsample\b|\btotal\b|\boverall\b|\baverage\b|\bmean\b|\bmedian\b"
    r"|\baggregate\b|\bdataset\b|\bacross\b|\bcombined\b|\bdistribution\b",
    re.IGNORECASE,
)

_COLUMN_BRACKET_RE = re.compile(r"[(（\[［].*?[)）\]］]")

#: In-sample and out-of-sample name one partition of the rows — the very cell a
#: backtest row is about — not the sample as a whole. Read as scope words they
#: blocked every result sentence of a quant memo that cited the row it restates.
_SAMPLE_PARTITION_RE = re.compile(
    r"樣本[內内外]|样本[内外]|\b(?:in|out[- ]of)[- ]sample\b", re.IGNORECASE
)


def _is_dataset_scope_claim(claim_text: str, row_columns: Iterable[str] = ()) -> bool:
    """True when a scope word in the claim speaks about the whole dataset.

    A scope word that is part of one of the row's own column names is the
    claim naming that cell, not the sample: a row of a per-condition summary
    table carries `median_processing_minutes`, and "a median processing time
    of 28 minutes" restates its cell. Counting that "median" as dataset scope
    blocked the honest sentence and sent its author to rewrite the metric out
    of it. Every other scope word still counts, so "the median across the
    sample" stays blocked on "across" and "sample".

    The row's cells are passed in with its column names, for the same reason:
    a row whose item is 「年收入合計」 states that total, and 「年收入合計 968.3
    萬元」 restates it.
    """
    column_words: set[str] = set()
    for column in row_columns:
        name = _COLUMN_BRACKET_RE.sub(" ", str(column or "")).casefold()
        column_words.update(re.findall(r"[a-z][a-z0-9]*", name))
        column_words.update(re.findall(r"[㐀-鿿]+", name))
    for match in _DATASET_SCOPE_RE.finditer(_SAMPLE_PARTITION_RE.sub(" ", claim_text or "")):
        word = match.group(0).casefold()
        if word in column_words or any(
            re.fullmatch(r"[㐀-鿿]+", w) and word in w for w in column_words
        ):
            continue
        return True
    return False


_CJK_NUMERAL_CHARS_RE = re.compile(r"[第一二三四五六七八九十百兩两〇零]")


def _column_mentions(claim_text: str, column: str, row_text: str = "") -> list[tuple[int, int]]:
    """Where the claim mentions this column by name, as spans; [] when it does not.

    Deliberately one-directional. A claim that names no column is left alone,
    because column names are English in exports whose reports are written in
    Chinese and demanding a mention would block honest work. But a claim that
    *does* name one has told us which cell it is talking about, and a number
    from a different cell is then not its evidence.

    A Chinese header is a compound a sentence rarely repeats whole:
    「回看 12 個月」 names 回看月數 without writing it. Two characters of the
    header that no other column of the row contains name it too; 年化 in
    年化報酬 and 年化波動 names neither, and 波動 does not name 年化波動 in a row
    whose portfolio is 低波動.
    """
    text = claim_text or ""
    name = _COLUMN_BRACKET_RE.sub(" ", str(column or ""))
    tokens = re.findall(r"[㐀-鿿]{2,}", name)
    spans = [
        match.span()
        for token in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", name)
        for match in re.finditer(re.escape(token), text, re.IGNORECASE)
    ] + [match.span() for token in tokens for match in re.finditer(re.escape(token), text)]
    if spans:
        return spans
    others = (row_text or "").replace(str(column or ""), " ")
    return [
        match.span()
        for token in tokens
        if len(token) >= 3
        for index in range(len(token) - 1)
        if token[index:index + 2] not in others
        # 「三次伸長為 10.2、9.9…」 is "the three readings", not 第三次伸長.
        and not _CJK_NUMERAL_CHARS_RE.search(token[index:index + 2])
        for match in re.finditer(re.escape(token[index:index + 2]), text)
    ]


def _figure_named_at(text: str, figures: list, mention: tuple[int, int]) -> int | None:
    """Index of the claim figure a column mention qualifies, or None.

    「準確率為 86.7%（標準差 1.4）」 names 標準差 for the 1.4 written after it,
    not for the 86.7 before it. The figure is the first one after the mention
    in its clause, or when none follows, the last one before it.
    """
    start, end = mention
    after = [
        (figure_start, index)
        for index, (_n, _u, figure_start, _e) in enumerate(figures)
        if figure_start >= end and not _CLAUSE_BREAK_RE.search(text[end:figure_start])
    ]
    if after:
        return min(after)[1]
    before = [
        (figure_end, index)
        for index, (_n, _u, _s, figure_end) in enumerate(figures)
        if figure_end <= start and not _CLAUSE_BREAK_RE.search(text[figure_end:start])
    ]
    return max(before)[1] if before else None


_LATIN_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9²³/-]{1,}")
_LATIN_TOKEN_STOPWORDS = {"the", "and", "for", "with", "per", "vs", "et", "al"}

#: Citation fields that name a source -- who wrote it, what it is called,
#: who issued it. Not the url or doi, whose path segments name nothing.
_CITATION_NAME_FIELDS = ("author", "in_text", "title", "container", "publisher", "description", "reference")


def _check_cross_script_tokens(claim_text: str, evidence_content: str) -> list[str]:
    """Check a CJK claim against Latin evidence on what the two can share.

    Across scripts the only vocabulary both sides write the same way is the
    technical kind a Chinese sentence keeps in Latin — NTU, CRM, R², a cited
    author's name. Where the claim carries such a token, it must appear in
    the evidence.

    A claim carrying none is passed: there is genuinely nothing to compare,
    and reporting it would block the ordinary honest case of a Chinese
    sentence summarising an English source in Chinese words. That gap is
    recorded as a documented evasion rather than papered over.
    """
    # Compared after NFKC, as the numbers are: a source printing "kgCO₂e/度"
    # and a claim writing "kgCO2e/度" name the same unit, and the subscript
    # digit alone made the token look absent.
    tokens = [
        token for token in _LATIN_TOKEN_RE.findall(unicodedata.normalize("NFKC", claim_text))
        if token.lower() not in _LATIN_TOKEN_STOPWORDS
    ]
    if not tokens:
        return []
    evidence_lower = unicodedata.normalize("NFKC", evidence_content).lower()
    missing = [token for token in tokens if token.lower() not in evidence_lower]
    coverage = 1 - len(missing) / len(tokens)
    # Same 0.40 floor the English term check uses, deliberately: two shapes
    # of the same rule in one file is how the neighbouring branch came to be
    # forgotten in the first place.
    if coverage >= 0.40:
        return []
    return [
        f"Claim terms not in evidence ({coverage:.0%} coverage across scripts, "
        f"threshold=40%): " + ", ".join(sorted(set(missing))[:5])
    ]


def _check_content_overlap(claim: dict, evidence: dict) -> list[str]:
    """Mismatch reasons for one claim against one evidence entry."""
    return [reason for _key, reason in _content_overlap_findings(claim, evidence)]


#: How many candidate figures a blocked-claim message prints before it stops
#: and says how many are left.
#:
#: Listing every number in the cited evidence is not thoroughness. One recorded
#: FS failure printed over a hundred figures and put the one the author needed
#: last in the line, which hands back the search the checker had already done.
#: Across the eight recorded runs the median failure message was 1,647
#: characters and the longest 7,209.
_MESSAGE_CANDIDATE_LIMIT = 6


def _candidate_summary(
    target: float | None,
    candidates: list[tuple[str, str]],
    limit: int = _MESSAGE_CANDIDATE_LIMIT,
) -> str:
    """The figures a reader should look at first, and a count of the rest.

    Ordered by distance from the number the claim asserts, because the value
    that explains the failure is nearly always the near miss — a unit apart, a
    decimal place apart, the neighbouring row — and never the hundredth entry
    in source order.
    """
    def distance(pair: tuple[str, str]) -> float:
        if target is None:
            return 0.0
        try:
            return abs(_normalize_number_str(pair[0]) - target)
        except (ValueError, TypeError):
            return float("inf")

    seen: set[str] = set()
    rendered: list[str] = []
    for number, unit in sorted(candidates, key=distance):
        text = f"{number}{unit}"
        if text in seen:
            continue
        seen.add(text)
        rendered.append(text)
    if not rendered:
        return "(none)"
    shown = rendered[:limit]
    remaining = len(rendered) - len(shown)
    joined = ", ".join(shown)
    return f"{joined}, and {remaining} more" if remaining else joined


def _content_overlap_findings(
    claim: dict,
    evidence: dict,
) -> list[tuple[tuple, str]]:
    """Verify claim content is grounded in evidence content.

    Returns (key, reason) pairs; empty means this evidence satisfies every
    check. The key names which check failed — ("number", "88.4", "%"),
    ("quote", …), ("terms",) — so a caller weighing several cited evidence
    can ask whether *any* of them satisfied a given check, rather than
    demanding that every one satisfy all of them.

    Checks:
    1. Quote overlap: if claim has "quoted text" markers, verify the quote
       appears verbatim (or near-verbatim) in evidence content.
    2. Numeric overlap: if claim mentions a number+unit, that exact pair
       must appear in evidence content (not just the same topic).
    3. Term overlap: key terms (≥5 chars, non-stopword) from claim should
       appear in evidence content.
    """
    import re

    claim_text = claim.get("claim_text", "")
    evidence_content = evidence.get("content", "") or evidence.get("quote", "")
    reasons = []

    if not evidence_content:
        return [(("content",), "Evidence content is empty — cannot verify claim grounding")]

    if _is_heading_only(evidence):
        return [((
            "heading",
        ), (
            "Evidence is a section heading and states nothing, so it cannot "
            "ground this claim — cite the text under the heading instead: "
            f"{evidence_content[:60]}"
        ))]

    if _is_question_only(evidence_content) and not _QUESTION_FRAMING_RE.search(claim_text):
        return [((
            "question",
        ), (
            "Evidence only asks a question and states no answer, so it cannot "
            f"ground this claim: {evidence_content.strip()[:80]!r}"
        ))]

    # 1. Quote overlap check — look for "quoted text" patterns in claim
    #    e.g., 'The system "compiles ASTs" is key' → check "compiles ASTs" in evidence
    #    Minimum length 4: short fabricated quotes ("audited") must not slip
    #    under the scanner; anything shorter is punctuation-level noise.
    quoted_phrases = [
        next(group for group in match if group)
        for match in _QUOTED_PHRASE_RE.findall(claim_text)
    ] + _REPORTED_SPEECH_RE.findall(claim_text)
    for phrase in quoted_phrases:
        # Strip trailing punctuation for matching
        phrase_stripped = phrase.rstrip('.,;:')
        if phrase_stripped.lower() not in evidence_content.lower():
            reasons.append((
                ("quote", phrase_stripped.lower()),
                f"Quoted phrase {phrase_stripped!r} not found verbatim in evidence",
            ))

    # 2. Numeric overlap check — claim numbers must appear in evidence
    claim_read, claim_figures = numbers_with_spans(claim_text)
    citation = evidence.get("citation") if isinstance(evidence.get("citation"), dict) else {}
    date_text = " ".join(
        str(part or "")
        for part in (evidence_content, evidence.get("source_file_name"), citation.get("title"))
    )
    stated_dates = [
        (start, end)
        for start, end, date in date_spans(claim_read)
        if states_date(date_text, date)
    ]
    claim_figures = [
        figure for figure in claim_figures
        if not any(start <= figure[2] < end for start, end in stated_dates)
    ]
    claim_numbers = [(number, unit) for number, unit, _start, _end in claim_figures]
    row_pairs = _row_numbers_with_unit(evidence_content)
    row_measured, row_bounded, row_labels = row_pairs if row_pairs else ([], [], [])
    is_raw_row = (
        row_pairs is not None
        and str(evidence.get("block_type", "")) in _RAW_ROW_BLOCK_TYPES
    )

    if is_raw_row and evidence.get("file_type") != "pdf" and claim_numbers and _is_dataset_scope_claim(
        claim_text, itertools.chain(*json.loads(evidence_content).items())
    ):
        return [((
            "dataset_scope",
        ), (
            "Claim states something about the whole dataset, but the evidence is "
            "a single data row, which says nothing about how many rows there are "
            "or how they are distributed — a matching digit in one record is a "
            "coincidence, not support. Cite the derived statistics built from "
            f"these rows, or register the one you need. Row: {evidence_content[:80]}"
        ))]

    # A figure in a column's own name — resolved_within_24h_pct — is the
    # definition the claim restates ("resolved within 24 hours"), not a reading.
    # So is a figure in the row's label, 「判讀一片 60 片電池模組時間」.
    header_numbers = [
        (number, number_unit)
        for column in {column for _n, _u, column in row_measured}
        for number, number_unit in _extract_numbers_with_unit(str(column).replace("_", " "))
    ] + row_labels

    mentions = (
        {
            column: _column_mentions(claim_read, column, evidence_content)
            for column in {column for _n, _u, column in row_measured}
        }
        if is_raw_row
        else {}
    )
    named_columns = {column for column, spans in mentions.items() if spans}
    # Only the figure a mention qualifies is tied to the named columns: in
    # 「準確率為 86.7%（標準差 1.4）」 the 86.7 is not a standard deviation.
    tied = {
        _figure_named_at(claim_read, claim_figures, span)
        for spans in mentions.values()
        for span in spans
    }

    for index, (num_str, unit) in enumerate(claim_numbers):
        try:
            claim_val = _normalize_number_str(num_str)
        except ValueError:
            continue

        # Search for same value in evidence (with same unit).
        #
        # A serialized row is read only through its cells. Scanning the raw
        # JSON text as well now that a bare number needs no unit would pull
        # "0.01" straight out of the string "<0.01" — the detection limit the
        # row parser deliberately files as a bound and not as a reading — and
        # a claim stating it as measured would pass.
        evidence_numbers = (
            list(row_measured)
            if row_pairs is not None
            else [
                (number, number_unit, "")
                for number, number_unit in _extract_numbers_with_unit(evidence_content)
            ]
        )
        # A claim that named a column is asking about that column. Reading its
        # figure out of a different cell is the same coincidence as reading a
        # sample size out of a review count, one row narrower.
        misplaced: list[str] = []
        unit_not_named = not any(
            _units_match(unit, ev_unit)
            for _ev_num, ev_unit, ev_column in evidence_numbers
            if ev_column in named_columns and ev_unit
        )
        if index in tied:
            kept = []
            for ev_num, ev_unit, ev_column in evidence_numbers:
                # 「負重 50 g」 does not write 砝碼質量_g, but a figure carrying
                # the unit of the column it sits in is that column's figure —
                # unless the claim named a column measured in that unit, which
                # is then the one it is reading (平均伸長 2.1 cm is not the
                # second trial's 2.1 cm).
                if ev_column in named_columns or (
                    unit and ev_unit and _units_match(unit, ev_unit) and unit_not_named
                ):
                    kept.append((ev_num, ev_unit, ev_column))
                elif _same_value(claim_val, ev_num) and _units_match(unit, ev_unit):
                    misplaced.append(f"{ev_column}={ev_num}")
            evidence_numbers = kept
        found = False
        bounded_match: tuple[str, str] | None = None
        for ev_num, ev_unit, ev_text in row_bounded:
            if not _units_match(unit, ev_unit):
                continue
            try:
                if abs(claim_val - _normalize_number_str(ev_num)) <= _value_tolerance(claim_val):
                    bounded_match = (ev_text, ev_unit)
                    break
            except ValueError:
                continue
        inflated_match: tuple[str, str] | None = None
        for ev_num, ev_unit, _ev_column in evidence_numbers:
            # Units must match (after normalization)
            if not _units_match(unit, ev_unit) and not _per_prefix_restated(
                unit, ev_unit, evidence_content
            ):
                continue
            try:
                ev_val = _normalize_number_str(ev_num)
            except ValueError:
                continue
            # Allow 1% tolerance for floating point
            if abs(claim_val - ev_val) > _value_tolerance(claim_val):
                continue
            if _decimal_places(num_str) <= _decimal_places(ev_num) and not _rounds_to(num_str, ev_num):
                continue
            if claim_val != ev_val and _decimal_places(num_str) > _decimal_places(ev_num):
                # Within tolerance, but the claim states more decimal places
                # than the evidence provides: "3.53%" is not a rounding of
                # "3.5%", it is precision the source never asserted.
                inflated_match = (ev_num, ev_unit)
                continue
            found = True
            break

        # Only the same figure in the same unit: a definition's 24h is no 24%,
        # and the unitless 60 of 「60 片」 is no 60% either.
        if not found and any(
            _same_value(claim_val, number)
            and (_units_match(unit, number_unit) if unit and number_unit else unit == number_unit)
            for number, number_unit in header_numbers
        ):
            found = True
        if not found:
            number_key = ("number", num_str, unit)
            if misplaced:
                reasons.append((number_key, (
                    f"Claim number {num_str!r}{unit} appears in this row only under "
                    f"{', '.join(misplaced)}, which is not the column the claim "
                    f"names ({', '.join(sorted(named_columns))}). A value in a "
                    "different field does not support it."
                )))
            elif bounded_match:
                reasons.append((number_key, (
                    f"Claim number {num_str!r}{unit} states as measured what the "
                    f"evidence gives only as a bound "
                    f"({bounded_match[0]!r}{bounded_match[1]} is a limit, "
                    f"not a reading)"
                )))
            elif inflated_match:
                reasons.append((number_key, (
                    f"Claim number {num_str!r}{unit} asserts more decimal "
                    f"precision than the evidence value "
                    f"{inflated_match[0]!r}{inflated_match[1]} supports"
                )))
            else:
                # Two different failures used to be reported with one sentence,
                # and an author could not tell which had happened: whether they
                # had written a number the source does not contain, or written
                # the right number against the wrong unit. The first is theirs
                # to fix; the second is often the gate being too strict, and
                # they could not distinguish them.
                unit_conflicts = sorted({
                    f"{ev_num}{ev_unit}"
                    for ev_num, ev_unit, _column in evidence_numbers
                    if _same_value(claim_val, ev_num) and not _units_match(unit, ev_unit)
                })
                ev_nums_str = _candidate_summary(
                    claim_val, [(n, u) for n, u, _column in evidence_numbers]
                )
                if unit_conflicts:
                    reasons.append((number_key, (
                        f"Claim number {num_str!r}{unit} states a unit the evidence "
                        f"does not: the evidence gives this value as "
                        f"{', '.join(unit_conflicts)}"
                    )))
                else:
                    span = claim_number_source_text(claim_text, num_str, unit)
                    where = f" — read from \u300c{span}\u300d" if span else ""
                    reasons.append((number_key, (
                        f"Claim number {num_str!r}{unit} is not stated in the evidence "
                        f"(evidence states: {ev_nums_str}){where}"
                    )))

            _number, _unit, start, end = claim_figures[index]
            if reasons and reasons[-1][0] == number_key and _in_range_or_bound(claim_read, start, end):
                key, message = reasons[-1]
                reasons[-1] = (key, message + (
                    "; if this range or bound is derived from source values, "
                    "register_derived_evidence can make a min/max or formula result citable"
                ))

    # 3. Term overlap — key terms from claim should appear in evidence.
    #    CJK-heavy evidence takes the bigram path for CJK claims. A non-CJK
    #    claim citing CJK-heavy evidence no longer gets a free pass: it falls
    #    back to the English term check (bilingual evidence rows still pass
    #    via their embedded English terms; garbled or purely-CJK evidence
    #    cannot ground an English claim, so it is reported).
    def _is_likely_non_ascii(text: str) -> bool:
        """Return True if text is >30% non-ASCII (CJK, Arabic, etc.)."""
        if not text:
            return False
        ascii_chars = sum(1 for c in text if ord(c) < 128)
        total = len(text)
        return total > 0 and (total - ascii_chars) / total > 0.3

    source_role = evidence.get("source_role", "primary_source")
    row_shaped = (
        row_pairs is not None
        or str(evidence.get("block_type", "")) == "derived_statistic"
    )
    # A row or a computed statistic speaks in its column names — "error_pct 欄
    # … 最小值 2.60 … 平均數 3.52" — so a claim in a person's words, 「誤差介於
    # 2.6% 至 4% 之間，平均 3.52%」, shares almost none of its vocabulary. When
    # two or more of the claim's figures were each found in it, the numbers
    # have already said which cells the claim is about; the vocabulary check
    # adds nothing and blocked the paraphrase the brief asks for.
    numbers_checked = len(claim_numbers) >= 2 and not any(
        key and key[0] == "number" for key, _reason in reasons
    )
    if row_shaped and numbers_checked:
        term_reasons: list[str] = []
    elif _is_likely_non_ascii(evidence_content):
        if len(_cjk_chars(claim_text)) >= 4:
            term_reasons = _check_cjk_overlap(
                claim_text, evidence_content, row_shaped=row_shaped
            )
        else:
            term_reasons = _check_term_overlap(
                claim_text, evidence_content, source_role,
                cross_language=True, row_shaped=row_shaped,
            )
    elif len(_cjk_chars(claim_text)) >= 4:
        # A Chinese claim citing English evidence — a report written in
        # Chinese that cites the English literature, which is the ordinary
        # case here. The English term check finds no [a-zA-Z]{5,} in a
        # Chinese claim, returns an empty key-term list and passes
        # unconditionally, so this was the one direction of the four with no
        # vocabulary check at all. The mirror (English claim, CJK evidence)
        # was closed earlier; this is its neighbour.
        #
        # The tokens it compares are often the source's own name: 「Deitsch
        # 等人」, 「IEA PVPS 報告」. The cited sentence rarely repeats them; the
        # citation the author declared for it does.
        citation = evidence.get("citation") if isinstance(evidence.get("citation"), dict) else {}
        named_by = " ".join(str(citation.get(field) or "") for field in _CITATION_NAME_FIELDS)
        term_reasons = _check_cross_script_tokens(claim_text, f"{evidence_content} {named_by}")
    else:
        term_reasons = _check_term_overlap(
            claim_text, evidence_content, source_role, row_shaped=row_shaped
        )
    # One key for both paths: they are two implementations of the same
    # "does the claim's vocabulary appear here" question, and a claim citing
    # a Chinese source and an English one is satisfied by either.
    reasons.extend((("terms",), reason) for reason in term_reasons)

    return reasons


def run_factuality_check_fd(
    sentence_map: list[dict],
    claim_matrix: dict,
    evidence_ledger: list[dict] | None = None,
) -> list[dict]:
    """Verify that wording_strength is consistent with evidence_grade.

    A sentence backed by low-grade evidence may not assert conclusions
    with "measured" certainty — it must be hedged.
    """
    evidence_by_id = {
        ev.get("evidence_id"): ev
        for ev in (evidence_ledger or [])
        if ev.get("evidence_id")
    }

    # Build claim_id → set of evidence_ids
    claims = claim_matrix.get("claims", [])
    claim_evidence_ids: dict[str, set[str]] = {}
    for claim in claims:
        cid = _claim_id(claim)
        if cid:
            claim_evidence_ids[cid] = set(claim.get("evidence_ids", []))

    results = []
    for sent in sentence_map:
        sentence_id = sent.get("sentence_id") or sent.get("sent_id", "<missing>")
        wording = str(sent.get("wording_strength") or "").lower()

        # Collect all evidence grades for this sentence via its claims
        linked_evidence_ids: list[str] = list(sent.get("evidence_ids", []))
        for cid in sent.get("claim_ids", []):
            linked_evidence_ids.extend(claim_evidence_ids.get(cid, []))

        if not linked_evidence_ids:
            continue

        # Determine the minimum (weakest) evidence grade
        grades = []
        for eid in linked_evidence_ids:
            ev = evidence_by_id.get(eid)
            if ev:
                g = str(ev.get("evidence_grade") or "low").lower()
                if g in _ALLOWED_WORDING_BY_GRADE:
                    grades.append(g)

        if not grades:
            continue

        # Use the weakest grade to validate wording
        weakest_grade = min(
            grades,
            key=lambda g: list(_ALLOWED_WORDING_BY_GRADE.keys()).index(g),
        )
        allowed = _ALLOWED_WORDING_BY_GRADE.get(weakest_grade, set())

        if wording and wording not in _VALID_WORDING_STRENGTHS:
            continue

        if wording and wording not in allowed:
            results.append({
                "sentence_id": sentence_id,
                "status": "blocked",
                "checker": "FD",
                "reason": (
                    f"Wording strength '{wording}' is not allowed for "
                    f"evidence_grade='{weakest_grade}' "
                    f"(allowed: {', '.join(sorted(allowed))})"
                ),
            })

    return results


def _revision_sidecar_mode(
    state: ReportState,
    sentence_map: list[dict],
    claim_matrix: dict,
    evidence_ledger: list[dict],
) -> bool:
    return (
        state.spec.get("task_intent") == "revise_existing"
        and bool(sentence_map)
        and bool(claim_matrix.get("claims"))
        and bool(evidence_ledger)
    )


#: A currency code or symbol with no number after it, and a thousands group
#: with no leading digits. Neither occurs in ordinary writing; both are the
#: fingerprint of a string-processing accident upstream — a shell that expanded
#: `$500` as a variable, a template that dropped a field, a regex that ate a
#: digit run. The sentence stays fluent afterwards, which is what makes it
#: dangerous: "每噸年產能約 US,000 的資本門檻" reads like a finished sentence and
#: a proofreader does not stop on it, where "US$9,999" would have been caught.
#: Only the symbol-prefix forms — "US$", "NT$", "HK$" — with the symbol and
#: the amount gone. The ISO codes are deliberately absent: "USD/噸" and "TWD/kg"
#: are how a column header legitimately names a unit, and flagging those would
#: report every price table in the corpus. What mangling produces is the *stem*
#: of a symbol form: US$500/噸 loses "$500" and leaves "US/噸".
_MANGLED_AMOUNT_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\b(?:US|NT|HK)(?=[/／])", "currency code with no amount"),
    (r"\b(?:US|NT|HK)\s*[,，]\s*\d", "currency code followed by a thousands group"),
    (r"[$€£¥₩＄]\s*(?![\d.])", "currency symbol with no amount"),
    (r"(?:約|约|approximately|approx\.?)\s*[/／]", "approximation marker with no amount"),
)

_MANGLED_AMOUNT_RE = tuple(
    (re.compile(pattern), reason) for pattern, reason in _MANGLED_AMOUNT_PATTERNS
)

#: Paragraphs, not sentences. Splitting on sentence punctuation cut URLs and
#: decimals in half — "https://…/2025/lfp-recycling" became two fragments, and
#: the half holding the citation then appeared to state no numbers at all.
#:
#: A paragraph is also the safer unit on the merits. It is a superset of the
#: sentences bound to a claim, so the check can miss a number that moved to a
#: neighbouring sentence, but it cannot invent a miss — and a false block here
#: costs an author a correct draft, which is the failure mode this project has
#: already had to repair once in FE.
_DRAFT_PARAGRAPH_SPLIT_RE = re.compile(r"\n\s*\n")

#: Workflow markers, removed before any number is read out of a sentence. An
#: evidence id is mostly hex — `[CITE:E_e8aa9edd_9532732fd7]` — so leaving the
#: marker in place fed "9532732" to the numeric extractor as though the author
#: had written it, and the comparison then ran against digits nobody typed.
_WORKFLOW_MARKER_RE = re.compile(r"\[(?:CITE|FIGURE|TABLE|Source|graphify):[^\]]*\]", re.IGNORECASE)


def find_mangled_amounts(text: str) -> list[tuple[str, str]]:
    """Fragments where a number was lost, as (fragment, reason).

    Cheap, and independent of any claim binding — it guards prose that no
    claim covers, which is exactly where the claim-level check below cannot
    reach.
    """
    findings: list[tuple[str, str]] = []
    for pattern, reason in _MANGLED_AMOUNT_RE:
        for match in pattern.finditer(text or ""):
            start = max(match.start() - 12, 0)
            fragment = " ".join(text[start:match.end() + 12].split())
            findings.append((fragment, reason))
    return findings


_NUMBER_UNITS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19,
}
_NUMBER_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90,
}
#: A capitalised number word opening a sentence: "Forty", "Twenty-five".
_SENTENCE_INITIAL_NUMBER_RE = re.compile(
    r"(?P<lead>^\s*|[.!?]\s+|\n\s*)"
    r"(?P<word>(?:Twenty|Thirty|Forty|Fifty|Sixty|Seventy|Eighty|Ninety)(?:-[a-z]+)?|"
    r"One|Two|Three|Four|Five|Six|Seven|Eight|Nine|Ten|Eleven|Twelve|Thirteen|"
    r"Fourteen|Fifteen|Sixteen|Seventeen|Eighteen|Nineteen)\b(?!-)"
)


def _spell_out_sentence_numbers(text: str) -> str:
    """Write a sentence-opening number word as digits, for reading numbers only.

    Style guides — APA among them — spell out a number that begins a sentence,
    so a methods section opens "Forty undergraduates…" for a claim that says
    40. FS read that as the 40 not being stated. Only a capitalised word at
    the start of a sentence is read; "one of them" inside a sentence is not a
    figure.
    """
    def replace(match: re.Match) -> str:
        word = match.group("word").lower()
        if "-" in word:
            tens, _, unit = word.partition("-")
            if tens not in _NUMBER_TENS or unit not in _NUMBER_UNITS or _NUMBER_UNITS[unit] > 9:
                return match.group(0)
            return match.group("lead") + str(_NUMBER_TENS[tens] + _NUMBER_UNITS[unit])
        return match.group("lead") + str(_NUMBER_TENS.get(word) or _NUMBER_UNITS[word])

    return _SENTENCE_INITIAL_NUMBER_RE.sub(replace, text or "")


def _claim_sentences(merged_text: str, evidence_ids: set[str]) -> list[str]:
    """Sentences of the draft that cite this claim's evidence.

    The sentence map records which claim a sentence serves but not the words
    it used, so the binding that can actually be read back is the [CITE:]
    marker standing in the prose. That is the same link the rest of the
    pipeline resolves, so a sentence found here is a sentence the reader will
    see attached to this claim.
    """
    if not evidence_ids:
        return []
    passages = []
    for passage in _DRAFT_PARAGRAPH_SPLIT_RE.split(merged_text or ""):
        cited = {
            cite_id.strip()
            for raw in re.findall(r"\[CITE:([^\]]+)\]", passage)
            for cite_id in re.split(r"[,;]", raw)
        }
        if cited & evidence_ids:
            passages.append(_WORKFLOW_MARKER_RE.sub(" ", passage))
    return passages


def _bound_figure_numbers(state, claim_id: str, outline: dict) -> list[tuple[str, str]]:
    """Numbers in the figures and tables the claim's sections carry.

    A figure is a legitimate place to state a number. Requiring the prose to
    repeat every value the table beside it already shows would push an author
    into writing the table out twice.
    """
    section_ids = {
        section_id
        for section_id, section in (outline.get("sections") or {}).items()
        if isinstance(section, dict) and claim_id in (section.get("claim_ids") or [])
    }
    if not section_ids:
        return []

    plan_path = run_dir_for(state) / "section_drafts" / "figure_plan.json"
    if not plan_path.exists():
        return []
    try:
        payload = json.loads(plan_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []

    numbers: list[tuple[str, str]] = []
    for figure in payload.get("figures", []) or []:
        if not isinstance(figure, dict):
            continue
        if figure.get("section_id") and figure["section_id"] not in section_ids:
            continue
        numbers.extend(
            _extract_numbers_with_unit(json.dumps(figure.get("data") or {}, ensure_ascii=False))
        )
    return numbers


def _covered(claim_number: tuple[str, str], available: list[tuple[str, str]]) -> bool:
    number, unit = claim_number
    try:
        value = _normalize_number_str(number)
    except ValueError:
        return True
    for other, other_unit in available:
        if not _units_match(unit, other_unit):
            continue
        try:
            if abs(value - _normalize_number_str(other)) <= _value_tolerance(value):
                return True
        except ValueError:
            continue
    return False


def run_factuality_check_fs(
    merged_text: str,
    claim_matrix: dict,
    state=None,
    outline: dict | None = None,
    sentence_map: list[dict] | None = None,
) -> list[dict]:
    """FS: does the drafted prose actually state what its claim asserts?

    FA checks that claim, evidence and sentence are linked. FE checks that the
    claim's numbers are in its evidence. Nothing checked the third leg — that
    the sentence the reader ends up with says the number the claim promised —
    so a figure could vanish between the claim matrix and the prose with every
    gate passing.

    That is not hypothetical. A claim asserting "US$500/噸 ... capex 約
    US$1,000/噸年產能" was drafted as "需約 US/噸的產品售價 ... 資本支出約
    US,000", the amounts eaten by a shell expanding `$500` as a variable. Every
    gate passed and it reached the delivered document.

    Compared per claim rather than per sentence, and against the union of
    everything the claim is attached to. One claim is often written as two or
    three sentences, and a sentence may set up rather than restate; demanding
    that each sentence repeat every figure would recreate the "copy the source
    or be blocked" failure FE was just repaired for.
    """
    # Which sentences carry each claim, so a blocked claim can name the lines
    # to edit instead of leaving the author to grep the merged draft for them.
    sentences_by_claim: dict[str, list[str]] = {}
    for entry in sentence_map or []:
        sentence_id = str(entry.get("sentence_id") or entry.get("sent_id") or "")
        if not sentence_id:
            continue
        for cid in entry.get("claim_ids", []) or []:
            sentences_by_claim.setdefault(str(cid), []).append(sentence_id)

    results: list[dict] = []
    for claim in claim_matrix.get("claims", []):
        claim_id = _claim_id(claim)
        if str(claim.get("status", "supported")).lower() in BLOCKING_CLAIM_STATUSES:
            continue

        asserted = _extract_numbers_with_unit(claim.get("claim_text", ""))
        if not asserted:
            continue

        evidence_ids = {str(eid) for eid in claim.get("evidence_ids", []) if eid}
        sentences = _claim_sentences(merged_text, evidence_ids)
        if not sentences:
            # No sentence in the draft carries this claim's citation. FA owns
            # that failure; reporting it again here would double-block it.
            continue

        available = _extract_numbers_with_unit(_spell_out_sentence_numbers(" ".join(sentences)))
        # "for six weeks" states the claim's 6 weeks.
        available += _extract_numbers_with_unit(re.sub(
            r"\b(?:" + "|".join(_NUMBER_UNITS) + r")\b",
            lambda match: str(_NUMBER_UNITS[match.group(0)]), " ".join(sentences),
        ))
        if state is not None and outline is not None:
            available.extend(_bound_figure_numbers(state, claim_id, outline))

        missing = [pair for pair in asserted if not _covered(pair, available)]
        if not missing:
            results.append({
                "claim_id": claim_id,
                "status": "verified",
                "checker": "FS",
                "reason": "Draft states every figure the claim asserts",
            })
            continue

        rendered = ", ".join(f"{number}{unit}" for number, unit in missing)
        try:
            target = _normalize_number_str(missing[0][0])
        except (ValueError, IndexError):
            target = None
        stated = _candidate_summary(target, available)
        located = sentences_by_claim.get(claim_id, [])
        where = f" Carried by {', '.join(located[:5])}." if located else ""
        results.append({
            "claim_id": claim_id,
            "status": "blocked",
            "checker": "FS",
            "reason": (
                f"Claim asserts {rendered}, which the drafted sentences do not state "
                f"(nearest stated: {stated}).{where} Either write the figure into the "
                f"prose, put it in a figure or table the section carries, or narrow "
                f"the claim."
            ),
        })
    return results


#: Words by which a sentence tells the reader that one quantity moves with
#: another, rather than merely reporting two values.
#:
#: Deliberately a list of assertions of *direction*. "最高" and "最多" are not
#: here: naming an extreme is a statement about one row, which FE already
#: checks against the evidence. What FT is for is the sentence that generalises
#: from rows to a relation.
_TREND_RE = re.compile(
    # 「X 愈高，Y 也愈高」 puts a clause break between the two halves, so the
    # comma has to be inside the span rather than a boundary for it.
    r"愈[^。；\n]{0,16}愈|越[^。；\n]{0,16}越"
    r"|隨著|隨[^。；\n]{0,8}(?:上升|下降|增加|減少|提高|降低|走高|走低)"
    r"|遞增|遞減|遞升|遞降|正相關|負相關|反向關係|正向關係|同向|反向|單調|单调"
    r"|rises with|falls with|increases with|decreases with"
    r"|the higher|the lower|monotonic|correlat",
    re.IGNORECASE,
)

#: The leading magnitude of a category label — "500+ bought in past month",
#: "1K+ bought in past month", "10K+ ...". Categories are otherwise unordered,
#: and a trend over an unordered axis is not a thing this checker can recompute.
_GROUP_MAGNITUDE_RE = re.compile(r"^\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*([KkMm萬万])?\s*\+?")
_GROUP_MAGNITUDE_SUFFIX = {"k": 1e3, "m": 1e6, "萬": 1e4, "万": 1e4}

_PLAIN_NUMBER_RE = re.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?")

#: Below this a table has no shape to disagree with: two groups are the pair
#: itself, and the check would be comparing the claim against nothing else.
_MIN_GROUPS_FOR_TREND = 3


def _group_magnitude(label: str) -> float | None:
    match = _GROUP_MAGNITUDE_RE.match(label or "")
    if not match:
        return None
    suffix = (match.group(2) or "").lower()
    return float(match.group(1).replace(",", "")) * _GROUP_MAGNITUDE_SUFFIX.get(suffix, 1)


def _category_token(label: str) -> str:
    """The part of a category label a sentence is likely to write.

    The table calls a group "500+ bought in past month"; the prose calls it
    "500+". Matching on the full label would find the first mention and miss
    the second, which is the mention that makes it a pair.

    Band labels are left whole by the caller. Cutting "0–30" down to its
    leading magnitude would leave the token "0", which occurs in most numbers
    on the page and would name a group the sentence never mentioned.
    """
    match = _GROUP_MAGNITUDE_RE.match(label or "")
    if match and match.end():
        return label[: match.end()].strip()
    return (label or "").strip()


def _cell_number(cell: str) -> float | None:
    """The figure in a rendered cell: "139.99 USD" -> 139.99, "—" -> None."""
    stripped = re.sub(r"[^0-9.\-]", "", str(cell or "").replace(",", ""))
    try:
        return float(stripped)
    except ValueError:
        return None


def _ordered_groups(evidence: dict) -> list[tuple[float, str, list]] | None:
    """The table's group rows with their position on the axis, and their name.

    Buckets are already in band order and the derivation says how many of them
    there are, so the total row at the bottom is excluded by count rather than
    by matching its label. Categories carry no order at all unless every label
    starts with a magnitude; where one does not, this returns None and the
    checker stands down — an unorderable axis is not a trend the tool can
    recompute, and refusing the sentence anyway would be blocking honest work
    over a limitation of the checker.
    """
    grid = evidence.get("table_grid") or {}
    rows = [row for row in (grid.get("rows") or []) if isinstance(row, list) and len(row) > 1]
    derivation = evidence.get("derivation") or {}
    try:
        group_count = int(derivation.get("groups") or 0)
    except (TypeError, ValueError):
        group_count = 0
    # Without a group count the total row cannot be told from a band, and a
    # bucket table read one row too long has "All" for its top end — which is
    # the value the ends test turns on. A table that does not say how many of
    # its rows are groups is one this checker declines to reorder.
    if group_count <= 0:
        return None
    body = rows[:group_count]
    if len(body) < _MIN_GROUPS_FOR_TREND:
        return None
    if derivation.get("grouping") == "buckets":
        return [(float(index), str(row[0]).strip(), row) for index, row in enumerate(body)]
    magnitudes = [_group_magnitude(row[0]) for row in body]
    if any(magnitude is None for magnitude in magnitudes):
        return None
    return [(magnitude, _category_token(row[0]), row)
            for magnitude, row in zip(magnitudes, body)]


def _stated_numbers(text: str) -> list[float]:
    values = []
    for token in _PLAIN_NUMBER_RE.findall(text or ""):
        try:
            values.append(float(token.replace(",", "")))
        except ValueError:
            continue
    return values


def _quoted_pair(named: list[tuple[float, str, list]], column: int,
                 stated: list[float]) -> list[tuple[float, float]]:
    """The cells of one column the claim actually wrote down.

    A pair, not a single value: one number matching one cell is a coincidence
    an integer count will produce often enough. Two cells of the same column,
    for two groups the sentence names, is the author reading that column.
    """
    quoted = []
    for magnitude, _token, row in named:
        value = _cell_number(row[column])
        if value is None:
            continue
        if any(abs(value - number) <= abs(value) * 1e-9 for number in stated):
            quoted.append((magnitude, value))
    return quoted


def _concordance(series: list[tuple[float, float]], rising: bool) -> tuple[int, int]:
    """Group pairs that agree with the asserted direction, and that do not."""
    agree = against = 0
    for (left_key, left), (right_key, right) in itertools.combinations(series, 2):
        if left_key == right_key or left == right:
            continue
        if ((right_key > left_key) == (right > left)) == rising:
            agree += 1
        else:
            against += 1
    return agree, against


def _trend_findings(claim: dict, evidence: dict, text: str) -> tuple[int, list[str]]:
    """(columns actually recomputed, reasons they failed).

    The count is not bookkeeping. A claim whose table has no order, or whose
    prose names one group rather than a pair, has not been checked — and a
    checker that files "verified" against a claim it stood down on is the
    thing FE's own comment in this file calls worse than no gate at all.
    """
    groups = _ordered_groups(evidence)
    if not groups:
        return 0, []
    # Which groups, and which numbers, come from the claim itself — never from
    # the surrounding prose. `text` reaches the neighbours: paragraphs are
    # matched by citation, so a claim sharing an evidence id with another one
    # picks up its sentences. Run against five independent acceptance reports,
    # a version that took the pair from `text` hard-blocked a correct one: the
    # direction came from a neighbouring paragraph, and 63 and 64 matched two
    # cells of a column the claim never discussed -- one a review-count median,
    # the other a listing count. The claim matrix is where a claim writes down
    # what it is reading, and that is what is read here.
    claim_text = claim.get("claim_text", "")
    named = [entry for entry in groups if entry[1] and entry[1] in claim_text]
    if len(named) < 2:
        return 0, []

    stated = _stated_numbers(claim_text)
    headers = (evidence.get("table_grid") or {}).get("headers") or []
    examined = 0
    reasons: list[str] = []
    for column in range(1, len(headers)):
        quoted = sorted(_quoted_pair(named, column, stated))
        if len(quoted) < 2 or quoted[0][1] == quoted[-1][1]:
            continue
        rising = quoted[-1][1] > quoted[0][1]

        series = sorted(
            (magnitude, _cell_number(row[column]))
            for magnitude, _token, row in groups
            if _cell_number(row[column]) is not None
        )
        if len(series) < _MIN_GROUPS_FOR_TREND:
            continue
        examined += 1
        agree, against = _concordance(series, rising)
        ends_flat = series[0][1] == series[-1][1]
        ends_agree = ends_flat or ((series[-1][1] > series[0][1]) == rising)
        if against <= agree or ends_agree:
            continue

        ordering = " | ".join(
            f"{token} {_cell_number(row[column]):g}"
            for _magnitude, token, row in sorted(groups, key=lambda entry: entry[0])
            if _cell_number(row[column]) is not None
        )
        direction = "rises" if rising else "falls"
        reasons.append(
            f"Claim reads {headers[column]!r} as something that {direction} with "
            f"{evidence.get('evidence_id')}'s groups, quoting 2 of {len(series)} of them. "
            f"Over all {len(series)}: {ordering}. "
            f"{against} of the {agree + against} ordered group pairs go the other way, "
            f"and so do the two ends. Either state the relation the table has, "
            f"name the subset the claim is about, or drop the direction."
        )
    return examined, reasons


# ----------------------------------------------------------------------
# FL: a band label the prose quotes must be a band the table has
# ----------------------------------------------------------------------

#: Everything the *table* might put between the two ends of a band. 到 and 至
#: are here because the membership line the grouped path writes spells its
#: bands 「1 至 2」, and that line is one of the two ways a band is stated.
_RANGE_DASH_RE = re.compile(r"[-‐-―−~～]|到|至")

#: A numeric range as a *claim* writes one: "1–3", "0-30", "200 – 500". 到 and
#: 至 are deliberately absent. They are ordinary Chinese connectives — a
#: recorded run says 「也只有 1 至 2 件商品」, meaning one or two products, and
#: reading that as a band label is how a checker blocks honest prose.
_PROSE_RANGE_RE = re.compile(
    r"(?<![0-9.])([0-9][0-9,]*(?:\.[0-9]+)?)\s*[-‐-―−~～]\s*"
    r"([0-9][0-9,]*(?:\.[0-9]+)?)(?![0-9.])"
)


def _normalized_range(text: str) -> str:
    """A range written any of the usual ways, in one spelling."""
    return _RANGE_DASH_RE.sub("-", str(text or "")).replace(",", "").replace(" ", "")


def _table_band_vocabulary(evidence: dict) -> tuple[set[str], set[str], list[str]]:
    """(normalized labels, the numbers they are built from, labels as printed).

    The second set is what makes the endpoint test possible: "5+" contributes
    the endpoint 5 without being a range, and a claim writing "5–8" against a
    table whose top band is "5+" is quoting a band that does not exist.
    """
    grid = evidence.get("table_grid") or {}
    derivation = evidence.get("derivation") or {}
    # Bucket tables only. A categorical table has no bands to mis-spell, and
    # its labels poison the endpoint test: "1K+ bought in past month" yields
    # the bare endpoint 1, against which every "1-2" in the document shares an
    # end. That is exactly how the first version of this blocked a correct
    # sentence in a recorded run.
    if derivation.get("grouping") != "buckets":
        return set(), set(), []
    try:
        group_count = int(derivation.get("groups") or 0)
    except (TypeError, ValueError):
        group_count = 0
    rows = [row for row in (grid.get("rows") or []) if isinstance(row, list) and row]
    body = rows[:group_count] if group_count > 0 else rows
    printed = [str(row[0]).strip() for row in body if str(row[0]).strip()]

    labels = {_normalized_range(label) for label in printed}
    # The membership line the grouped path already writes — "各組實際涵蓋的值：
    # 1–2=1 至 2, ..." — states the same bands a second way, and an author who
    # copied from there is quoting the table.
    for member in derivation.get("band_members") or []:
        labels.add(_normalized_range(member))
    endpoints: set[str] = set()
    for label in labels:
        endpoints.update(_PLAIN_NUMBER_RE.findall(label))
    return labels, endpoints, printed


def run_factuality_check_fl(
    claim_matrix: dict,
    evidence_ledger: list[dict],
) -> list[dict]:
    """FL: a band the prose names must be a band the cited table has.

    A delivered report called a row labelled `1–2` 「1–3 星區間 49 則評論」 three
    times. The row is right and the 49 is right, so FE — which compares numbers
    — found nothing; 1–3 stars is 68 reviews, and the reader was handed the
    wrong interval. Three independent blind judges caught it and six checkers
    passed it.

    It is the band-label repair one layer up. The labels were corrected at the
    naming end so a group is called by what it holds; nothing was looking at
    prose still quoting the old spelling.

    Not auto-corrected, because the sentence is ambiguous: an author writing
    「1–3 星區間 49 則評論」 may mean the row (and should write 1–2) or may mean
    1–3 stars (and the 49 is then wrong too). Fix what is unambiguous, block
    what is not — the same split as the section-id heading strip.

    Four conditions, all required:

    1. the claim cites evidence carrying a computed group table;
    2. its own text writes something shaped like a numeric band;
    3. that band appears in none of the cited tables, by label or by the
       membership line they already print;
    4. it shares an endpoint with a band that does exist.

    (4) is what keeps ordinary prose out. A Chinese report says 「3–5 個工作
    天」 and 「1–2 個百分點」 in the same paragraph as a price-band table, and
    neither is a mislabel. A band written wrong is nearly always wrong at one
    end; a range matching at neither end is talking about something else. The
    cost is the author who gets both ends wrong, and that miss is accepted: the
    hard constraint here is no false blocks, not maximum catch.
    """
    by_id = {
        str(entry.get("evidence_id")): entry
        for entry in evidence_ledger
        if isinstance(entry, dict) and entry.get("table_grid")
    }
    if not by_id:
        return []

    results: list[dict] = []
    for claim in claim_matrix.get("claims", []):
        if str(claim.get("status", "supported")).lower() in BLOCKING_CLAIM_STATUSES:
            continue
        evidence_ids = {str(eid) for eid in claim.get("evidence_ids", []) if eid}
        cited = [by_id[eid] for eid in sorted(evidence_ids) if eid in by_id]
        if not cited:
            continue

        # The union of every table the claim cites, for the same reason FE
        # takes the union: citing two tables means the claim rests on both, and
        # a band present in either is a band the claim is entitled to name.
        labels: set[str] = set()
        endpoints: set[str] = set()
        printed: list[str] = []
        for evidence in cited:
            table_labels, table_endpoints, table_printed = _table_band_vocabulary(evidence)
            labels |= table_labels
            endpoints |= table_endpoints
            printed.extend(table_printed)
        if not labels:
            continue

        claim_text = _normalized_range(claim.get("claim_text", ""))
        seen: set[str] = set()
        for match in _PROSE_RANGE_RE.finditer(claim_text):
            written = match.group(0)
            if written in labels or written in seen:
                continue
            low, high = match.group(1), match.group(2)
            if low not in endpoints and high not in endpoints:
                continue
            seen.add(written)
            shared = sorted({end for end in (low, high) if end in endpoints})
            results.append({
                "claim_id": _claim_id(claim),
                "status": "blocked",
                "checker": "FL",
                "reason": (
                    f"Claim names the band {written!r}, which is not a row of the "
                    f"table(s) it cites. Their rows are: {', '.join(printed)}. It "
                    f"shares the endpoint {', '.join(shared)} with one of them, so "
                    f"this reads as the wrong spelling of a real band rather than a "
                    f"different quantity — and the figures beside it belong to the "
                    f"row that does exist. Write the row's own label, or, if the "
                    f"claim really is about {written!r}, register that band and "
                    f"restate the figures from it."
                ),
            })
    return results


# ----------------------------------------------------------------------
# FT2: a direction asserted between two columns of one computed table
# ----------------------------------------------------------------------


def _named_columns(claim_text: str, headers: list) -> list[int]:
    """Column indices whose header the claim writes down.

    Required, not defensive. FT already hard-blocked one correct claim by
    inferring which column a pair of numbers came from — 63 and 64 matched a
    review-count median and a listing count in a table the claim never
    discussed. Two columns is a larger coincidence space than one, so the claim
    has to name the pair it is relating rather than have it guessed.
    """
    found: list[int] = []
    for index in range(1, len(headers)):
        header = str(headers[index] or "").strip()
        if header and header in claim_text:
            found.append(index)
    return found


def _covariation_findings(claim: dict, evidence: dict) -> tuple[int, list[str]]:
    """(column pairs recomputed, reasons they failed)."""
    groups = _ordered_groups(evidence)
    if not groups:
        return 0, []
    claim_text = claim.get("claim_text", "")
    named = [entry for entry in groups if entry[1] and entry[1] in claim_text]
    if len(named) < 2:
        return 0, []

    headers = (evidence.get("table_grid") or {}).get("headers") or []
    columns = _named_columns(claim_text, headers)
    if len(columns) < 2:
        return 0, []

    stated = _stated_numbers(claim_text)

    def written(value: float | None) -> bool:
        return value is not None and any(
            abs(value - number) <= abs(value) * 1e-9 for number in stated
        )

    examined = 0
    reasons: list[str] = []
    for left, right in itertools.combinations(columns, 2):
        # The groups where the claim wrote down *both* cells. That pair of
        # pairs fixes the direction it asserts between the two columns;
        # anything less and the relation is being inferred.
        anchors = sorted(
            (magnitude, _cell_number(row[left]), _cell_number(row[right]))
            for magnitude, _token, row in named
            if written(_cell_number(row[left])) and written(_cell_number(row[right]))
        )
        if len(anchors) < 2:
            continue
        first, last = anchors[0], anchors[-1]
        if first[1] == last[1] or first[2] == last[2]:
            continue
        asserted_direct = (last[1] > first[1]) == (last[2] > first[2])

        series = sorted(
            (magnitude, _cell_number(row[left]), _cell_number(row[right]))
            for magnitude, _token, row in groups
            if _cell_number(row[left]) is not None and _cell_number(row[right]) is not None
        )
        if len(series) < _MIN_GROUPS_FOR_TREND:
            continue
        examined += 1

        agree = against = 0
        for (_ka, la, lb), (_kb, ra, rb) in itertools.combinations(series, 2):
            if la == ra or lb == rb:
                continue
            if ((ra > la) == (rb > lb)) == asserted_direct:
                agree += 1
            else:
                against += 1

        low_end, high_end = series[0], series[-1]
        ends_flat = low_end[1] == high_end[1] or low_end[2] == high_end[2]
        ends_agree = ends_flat or (
            ((high_end[1] > low_end[1]) == (high_end[2] > low_end[2])) == asserted_direct
        )
        if against <= agree or ends_agree:
            continue

        relation = "moves with" if asserted_direct else "moves against"
        ordering = " | ".join(
            f"{token} {_cell_number(row[left]):g}/{_cell_number(row[right]):g}"
            for _magnitude, token, row in sorted(groups, key=lambda entry: entry[0])
            if _cell_number(row[left]) is not None and _cell_number(row[right]) is not None
        )
        reasons.append(
            f"Claim reads {headers[left]!r} as something that {relation} "
            f"{headers[right]!r} across {evidence.get('evidence_id')}'s groups, "
            f"anchoring on 2 of {len(series)}. Over all {len(series)} "
            f"({headers[left]}/{headers[right]}): {ordering}. "
            f"{against} of the {agree + against} ordered group pairs go the other "
            f"way, and so do the two ends. Either state the relation the table "
            f"has, name the subset the claim is about, or drop the direction."
        )
    return examined, reasons


def run_factuality_check_ft2(
    merged_text: str,
    claim_matrix: dict,
    evidence_ledger: list[dict],
) -> list[dict]:
    """FT2: a relation asserted *between two columns* of one computed table.

    FT's fifth condition is that the claim quotes a pair of cells from **one
    column**, which fixes the column and the direction. That is a structural
    limit, not a policy: a sentence relating two columns — "the band with the
    densest supply has the fewest reviews, the band with the thinnest supply
    the most" — names no single column, so FT stands down and files nothing.

    Same arithmetic one dimension over. Order the groups, take the direction
    from the cells the claim itself wrote down for both columns, then count
    concordant and discordant group pairs across the whole table and check the
    two ends. Blocked only when the ordered pairs and the ends both disagree —
    the single-condition version of FT took out six honest claims on tables
    that were merely noisy.

    Known coverage limit, measured rather than assumed: the sentence that
    motivated this checker does not trip it. Over the seven price bands of the
    table it cited, 14 of 20 ordered pairs agree with the inverse relation and
    both ends agree; what was wrong with that sentence was calling the relation
    "the strongest structural signal in this data", which is a claim about
    strength, not about direction. Arithmetic cannot see that, and this
    project's boundary says a checker does not try.
    """
    by_id = {
        str(entry.get("evidence_id")): entry
        for entry in evidence_ledger
        if isinstance(entry, dict) and entry.get("table_grid")
    }
    if not by_id:
        return []

    results: list[dict] = []
    for claim in claim_matrix.get("claims", []):
        if str(claim.get("status", "supported")).lower() in BLOCKING_CLAIM_STATUSES:
            continue
        evidence_ids = {str(eid) for eid in claim.get("evidence_ids", []) if eid}
        cited = [by_id[eid] for eid in sorted(evidence_ids) if eid in by_id]
        if not cited:
            continue

        text = " ".join(
            [claim.get("claim_text", "")] + _claim_sentences(merged_text, evidence_ids)
        )
        if not _TREND_RE.search(text):
            continue

        examined = 0
        reasons: list[str] = []
        for evidence in cited:
            pairs, failures = _covariation_findings(claim, evidence)
            examined += pairs
            reasons.extend(failures)
        if not examined:
            continue

        results.append({
            "claim_id": _claim_id(claim),
            "status": "blocked" if reasons else "verified",
            "checker": "FT2",
            "reason": " ".join(reasons) if reasons else (
                "Relation asserted between two columns of a computed table holds "
                "across all its groups"
            ),
        })
    return results


def run_factuality_check_ft(
    merged_text: str,
    claim_matrix: dict,
    evidence_ledger: list[dict],
) -> list[dict]:
    """FT: a trend read out of a group table must be in the whole table.

    FA, FB, FE, FS and FD all compare *text* with *text* — the claim's numbers
    against the evidence's numbers, the prose against the claim. Every one of
    them passes a sentence whose figures are real and whose reading of them is
    not. A blind judge found exactly that in a delivered report: 「銷量級距愈
    高的組別，價格中位數也愈高」, citing a table whose fifteen sales tiers put
    the three highest-volume groups at the three lowest prices. Both quoted
    numbers were in the evidence. Every gate passed it.

    So this one does not read the evidence text. It reads the grid the pipeline
    computed, orders the groups, and recomputes the relation the sentence
    asserts. A finding needs all of:

    1. the claim cites evidence carrying a computed group table;
    2. its prose asserts a direction, not just two values;
    3. it names at least two of that table's groups;
    4. the groups have an order the tool can recompute — bucket bands, or
       category labels that all start with a magnitude;
    5. the claim quotes a *pair* of cells from one column, fixing which column
       and which direction it is reading;
    6. that column, over every group, disagrees on the balance of ordered pairs
       **and** at its two ends.

    Both parts of (6) are required. A majority alone fires on tables that are
    merely noisy, which in a trial over one authored report meant six honest
    claims blocked for columns their prose never generalised about. Demanding
    the ends as well left one finding: the defect this was built for.

    Arithmetic over rows the tool already owns, in the same shape as ``expect``
    — no semantic layer, no reading of what the sentence means. It is the next
    rung of the rule that one data row cannot ground a claim about a dataset:
    two rows cannot ground a trend.
    """
    by_id = {
        str(entry.get("evidence_id")): entry
        for entry in evidence_ledger
        if isinstance(entry, dict) and entry.get("table_grid")
    }
    if not by_id:
        return []

    results: list[dict] = []
    for claim in claim_matrix.get("claims", []):
        if str(claim.get("status", "supported")).lower() in BLOCKING_CLAIM_STATUSES:
            continue
        evidence_ids = {str(eid) for eid in claim.get("evidence_ids", []) if eid}
        cited = [by_id[eid] for eid in sorted(evidence_ids) if eid in by_id]
        if not cited:
            continue

        text = " ".join(
            [claim.get("claim_text", "")] + _claim_sentences(merged_text, evidence_ids)
        )
        if not _TREND_RE.search(text):
            continue

        examined = 0
        reasons: list[str] = []
        for evidence in cited:
            columns, failures = _trend_findings(claim, evidence, text)
            examined += columns
            reasons.extend(failures)
        if not examined:
            continue

        claim_id = _claim_id(claim)
        if reasons:
            results.append({
                "claim_id": claim_id,
                "status": "blocked",
                "checker": "FT",
                "reason": " ".join(reasons),
            })
        else:
            results.append({
                "claim_id": claim_id,
                "status": "verified",
                "checker": "FT",
                "reason": "Trend asserted over a computed table holds across all its groups",
            })
    return results


def _revision_plan_links(state: ReportState) -> list[dict]:
    """The claim links a revision plan makes, read as sentence-map rows for FA.

    In revise_existing the document is the base document with revision_plan.json
    applied; section drafts are not merged into it. Each change already names
    the claims and evidence it states, which is the link FA checks, but FA read
    only the drafts' sentence map — so a claim carried by a revision change and
    by no draft was blocked as "does not appear in sentence_map", and the only
    way through was to write a draft sentence that never reaches the reader.
    """
    if state.spec.get("task_intent") != "revise_existing":
        return []
    from ..state import run_dir_for

    plan = _load_json(run_dir_for(state) / "revision_plan.json")
    links = []
    for index, change in enumerate(plan.get("changes") or []):
        if not isinstance(change, dict) or not change.get("claim_ids"):
            continue
        links.append({
            "sentence_id": f"revision_change_{index}",
            "section_id": str(change.get("section_id") or ""),
            "claim_ids": list(change.get("claim_ids") or []),
            "evidence_ids": list(change.get("evidence_ids") or []),
        })
    return links


def _user_supplied_text(state: ReportState, run_dir: Path) -> dict[str, str]:
    """What the user gave outside the source files: the request, the cover fields, the base document."""

    def strings(value: object) -> list[str]:
        if isinstance(value, dict):
            return [text for item in value.values() for text in strings(item)]
        if isinstance(value, list):
            return [text for item in value for text in strings(item)]
        return [str(value)] if isinstance(value, (str, int, float)) and not isinstance(value, bool) else []

    front = {
        key: value for key, value in (_load_json(run_dir / "front_matter.json") or {}).items()
        if key not in ("title", "short_title")  # the author's words: checked, not a source
    }
    base = _load_json(run_dir / "base_document_sections.json")
    return {
        "the request": str(state.spec.get("user_prompt") or ""),
        "front_matter.json": "\n".join(strings(front)),
        "the base document": "\n".join(strings(base)),
    }


def run_factuality_check(state: ReportState) -> ReportState:
    """T13: FACTUALITY_CHECK - verify claims vs evidence."""
    run_dir = WORKFLOW_RUNS_DIR / state.job_id
    sentence_map = _load_jsonl(state.drafts.get("sentence_map_path", ""))
    evidence_ledger = _load_jsonl(state.sources.get("evidence_ledger_path", ""))
    claim_matrix = _load_json(run_dir / "claim_matrix.json") or state.plan.get("claim_matrix", {})
    outline = _load_json(run_dir / "outline.json") or state.plan.get("outline", {})

    if not sentence_map:
        raise QAHardBlockError("Sentence map is empty")
    if not evidence_ledger:
        raise QAHardBlockError("Evidence ledger is empty")
    if not claim_matrix.get("claims"):
        raise QAHardBlockError("Claim matrix is empty")

    results_fa = run_factuality_check_fa(
        sentence_map + _revision_plan_links(state), claim_matrix, evidence_ledger
    )
    all_results = run_factuality_check_fb(results_fa, claim_matrix, evidence_ledger)
    checkers_run = ["FA", "FB"]

    # FE — does the claim's content appear in the evidence it cites?
    #
    # This used to run only under --deep-audit, which meant it did not run on
    # the publish path at all. Everything a caller saw said otherwise: the
    # plugin advertises that every claim must trace to its sources, and the
    # delivery summary reported "Factuality: pass (44 verified)". What had
    # actually been checked was FA (the ids line up) and FS (the prose repeats
    # the claim's own figures) — both internal consistency, neither a
    # comparison against the evidence. A median nobody had recorded passed
    # because the author wrote the same number twice.
    #
    # An off-by-default gate that the summary reports as passing is worse than
    # no gate: it spends the reader's trust without doing the work.
    deep_audit = state.flags.get("deep_audit", False)
    revision_sidecar_mode = _revision_sidecar_mode(state, sentence_map, claim_matrix, evidence_ledger)
    advisory_results: list[dict] = []
    if deep_audit or not revision_sidecar_mode:
        all_results = run_factuality_check_fe(all_results, claim_matrix, evidence_ledger)
        checkers_run.append("FE")

    # FS: the drafted prose must state what its claim asserts. Unlike FE this
    # runs on every job, not only under --deep-audit: the failure it catches
    # is a number going missing between the claim matrix and the page, which
    # no other gate looks at and which has already shipped once.
    merged_text = ""
    prose_counts: dict = {}
    merged_path = state.drafts.get("merged_draft_md") or str(run_dir / "merged_draft.md")
    if merged_path and Path(merged_path).exists():
        merged_text = Path(merged_path).read_text(encoding="utf-8")
    if merged_text and not revision_sidecar_mode:
        all_results.extend(
            run_factuality_check_fs(
                merged_text, claim_matrix, state, outline, sentence_map
            )
        )
        checkers_run.append("FS")

        # FT: a direction read out of a computed table must be in the table.
        # Runs on the same path as FS and for the same reason — the sentence
        # the reader ends up with is the thing being checked, and the reading
        # it puts on the numbers is not something any text comparison sees.
        ft_results = run_factuality_check_ft(merged_text, claim_matrix, evidence_ledger)
        if ft_results:
            all_results.extend(ft_results)
            checkers_run.append("FT")

        # FT2: the same reading, between two columns rather than along one.
        # FT's pair-of-cells-from-one-column condition is structural, so a
        # sentence relating supply density to review depth names no column and
        # FT files nothing about it.
        ft2_results = run_factuality_check_ft2(merged_text, claim_matrix, evidence_ledger)
        if ft2_results:
            all_results.extend(ft2_results)
            checkers_run.append("FT2")

    # FU: every other gate starts from the claim list, so a figure or a
    # "(Smith, 2019)" that only the prose states reached the .docx unread.
    if merged_text:
        # Imported here: draft_check, whose figure reader this uses, imports this module.
        from .prose_check import prose_results

        title = str((_load_json(run_dir / "front_matter.json") or {}).get("title") or "").strip()
        fu_results, prose_counts = prose_results(
            f"# {title}\n\n{merged_text}" if title else merged_text,
            evidence_ledger,
            [] if revision_sidecar_mode else claim_matrix.get("claims", []),
            _load_json(run_dir / "section_drafts" / "figure_plan.json"),
            _user_supplied_text(state, run_dir),
        )
        all_results.extend(fu_results)
        checkers_run.append("FU")

    # FL: a band the prose names must be a band the cited table has. Reads the
    # claim matrix rather than the merged draft, so unlike FS and FT it runs
    # whether or not a draft exists yet — the mislabel is in the claim before
    # it is in the page.
    fl_results = run_factuality_check_fl(claim_matrix, evidence_ledger)
    if fl_results:
        all_results.extend(fl_results)
        checkers_run.append("FL")

    # F2: wording strength vs evidence grade (FD)
    results_fd = run_factuality_check_fd(sentence_map, claim_matrix, evidence_ledger)
    if revision_sidecar_mode and not deep_audit:
        advisory_results.extend({**result, "status": "advisory"} for result in results_fd)
    else:
        all_results.extend(results_fd)
        checkers_run.append("FD")

    blocked_count = sum(1 for result in all_results if result["status"] == "blocked")
    verified_count = sum(1 for result in all_results if result["status"] == "verified")

    run_dir.mkdir(parents=True, exist_ok=True)
    factuality_report = {
        "claims": all_results,
        "advisory": advisory_results,
        "prose_check": prose_counts,
        "blocked_count": blocked_count,
        "verified_count": verified_count,
        # Which gates actually ran, and what a "verified" line means. Reporting
        # a count without either was how "Factuality: pass (44 verified)" came
        # to describe a run in which no claim had been compared against its
        # evidence at all.
        "checkers_run": checkers_run,
        "checker_descriptions": {
            "FA": "claim, evidence and sentence ids link up",
            "FB": "a statistical claim cites quantitative evidence",
            "FE": "the claim's numbers, quotes and terms appear in the evidence it cites",
            "FS": "the drafted prose states every figure its claim asserts",
            "FT": "a trend asserted over a computed group table holds across all its groups",
            "FT2": (
                "a relation asserted between two columns of a computed group "
                "table holds across all its groups"
            ),
            "FL": (
                "a band the claim names is a row the cited table has, not a "
                "neighbouring spelling of one"
            ),
            "FD": "wording strength is allowed by the weakest cited evidence grade",
            "FU": (
                "every figure and author-year citation in the prose, headings, "
                "captions and tables is in the sources or the request"
            ),
        },
        "verified_means": (
            "Every checker listed in checkers_run examined this claim and found "
            "no violation. It is a deterministic, lexical comparison against the "
            "supplied evidence — not an external fact check, and not a judgement "
            "that the claim is true."
        ),
        "sidecars_consumed": {
            "claim_matrix": bool(claim_matrix.get("claims")),
            "sentence_map": bool(sentence_map),
            "evidence_ledger": bool(evidence_ledger),
            "outline": bool(outline.get("sections")),
        },
        "deep_audit": bool(deep_audit),
        "revision_sidecar_mode": bool(revision_sidecar_mode),
    }

    factuality_path = run_dir / "factuality_report.json"
    with open(factuality_path, "w", encoding="utf-8") as f:
        json.dump(factuality_report, f, indent=2)

    state.qa["factuality_report_path"] = str(factuality_path)
    return state
