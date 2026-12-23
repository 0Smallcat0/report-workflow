"""Report profile registry and inference helpers.

Profiles are the public report-shape contract. They replace the older
family/detail split with one semantic ID per report type.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class ReferenceTemplatePolicy:
    default_mode: str = "style_reference"
    fixed_template_prompt_markers: tuple[str, ...] = (
        "exact format",
        "exact cover",
        "same format",
        "same cover",
        "完全照格式",
        "完全照封面",
        "相同格式",
        "相同封面",
        "固定模板",
    )


@dataclass(frozen=True)
class ReportProfile:
    profile_id: str
    display_name: str
    blueprint_file: str
    policy_id: str
    aliases: tuple[str, ...] = ()
    description: str = ""
    evidence_backed_claims: bool = True
    section_contract_required: bool = True
    strictness: str = "medium"
    reference_template: ReferenceTemplatePolicy = field(default_factory=ReferenceTemplatePolicy)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["reference_template"]["fixed_template_prompt_markers"] = list(
            self.reference_template.fixed_template_prompt_markers
        )
        return data


PROFILE_REGISTRY: dict[str, ReportProfile] = {
    "engineering_lab_report": ReportProfile(
        profile_id="engineering_lab_report",
        display_name="Engineering Lab Report",
        blueprint_file="engineering_lab_report.yaml",
        policy_id="engineering_lab_report",
        aliases=("engineering report", "lab report", "experiment report", "工程報告", "實驗報告"),
        description=(
            "Engineering experiment reports with requirement, unit, formula, "
            "calculation, figure/table, and Chinese render QA contracts."
        ),
        strictness="high",
    ),
    "academic_paper": ReportProfile(
        profile_id="academic_paper",
        display_name="Academic Paper",
        blueprint_file="academic_paper.yaml",
        policy_id="academic_paper",
        aliases=("academic report", "research paper", "學術報告", "研究論文"),
        strictness="high",
    ),
    "quant_research_memo": ReportProfile(
        profile_id="quant_research_memo",
        display_name="Quantitative Research Memo",
        blueprint_file="quant_research_memo.yaml",
        policy_id="business_report",
        aliases=("backtest report", "backtest", "research memo", "quant memo",
                 "trading strategy report", "回測報告", "回测报告", "量化研究",
                 "研究備忘", "策略報告"),
        description=(
            "Internal quantitative research memo: what was tested, what held, "
            "what was falsified, and what the sample cannot support. Findings "
            "lead, and a robustness section is required."
        ),
        strictness="medium",
    ),
    "business_report": ReportProfile(
        profile_id="business_report",
        display_name="Business Report",
        blueprint_file="business_report.yaml",
        policy_id="business_report",
        aliases=("work report", "business", "business report", "工作報告", "商業報告"),
        strictness="medium",
    ),
    "proposal": ReportProfile(
        profile_id="proposal",
        display_name="Proposal",
        blueprint_file="proposal.yaml",
        policy_id="proposal",
        aliases=("proposal", "企劃書", "提案"),
        strictness="medium",
    ),
    "admissions_report": ReportProfile(
        profile_id="admissions_report",
        display_name="Admissions Report",
        blueprint_file="admissions_report.yaml",
        policy_id="admissions_report",
        aliases=("admissions", "graduate school", "application", "申請報告", "入學申請"),
        strictness="high",
    ),
    "admissions_project_report": ReportProfile(
        profile_id="admissions_project_report",
        display_name="Admissions Project Report",
        blueprint_file="admissions_project_report.yaml",
        policy_id="admissions_project_report",
        aliases=("admissions project report", "application project report", "申請專案"),
        strictness="medium",
    ),
    "custom": ReportProfile(
        profile_id="custom",
        display_name="Custom Report",
        blueprint_file="custom.yaml",
        policy_id="custom",
        aliases=("custom", "hybrid", "自訂", "其他"),
        strictness="medium",
    ),
}


PROFILE_IDS = tuple(PROFILE_REGISTRY)


def normalize_profile_id(value: str | None) -> str | None:
    if not value:
        return None
    raw = value.strip().lower().replace("-", "_").replace(" ", "_")
    if raw in PROFILE_REGISTRY:
        return raw
    for profile_id, profile in PROFILE_REGISTRY.items():
        aliases = {alias.lower().replace("-", "_").replace(" ", "_") for alias in profile.aliases}
        if raw in aliases:
            return profile_id
    return raw


#: What someone applying to a Taiwanese university actually calls the document.
#: Every other profile below carries its Chinese vocabulary — 工程報告, 實驗報告,
#: 企劃書, 提案, 工作報告, 商業報告, 自訂 — and this one carried only 申請, a
#: generic verb rather than a name for the thing. So the two admissions profiles,
#: and the gates written for them, could not be reached by the words their users
#: type: 備審資料 fell through to academic_paper, a different document with
#: different sections and a bibliography requirement it cannot meet.
_ADMISSIONS_TOKENS = (
    "admissions",
    "graduate school",
    "application",
    "申請",
    "備審",
    "推甄",
    "自傳",
    "讀書計畫",
    "學習歷程",
)

#: The project variant. 專案 is the business sense; a student's is a 專題.
_ADMISSIONS_PROJECT_TOKENS = (
    "project report",
    "academic project",
    "project introduction",
    "internal architecture",
    "專案",
    "專題",
)


def infer_report_profile(user_prompt: str) -> str:
    text = (user_prompt or "").lower()
    if any(
        token in text
        for token in ("工程報告", "實驗報告", "lab report", "experiment report", "engineering report")
    ):
        return "engineering_lab_report"
    if (
        any(token in text for token in ("admissions project", "application project", "申請專案"))
        or (
            any(token in text for token in _ADMISSIONS_TOKENS)
            and any(token in text for token in _ADMISSIONS_PROJECT_TOKENS)
        )
    ):
        return "admissions_project_report"
    if any(token in text for token in _ADMISSIONS_TOKENS):
        return "admissions_report"
    if any(token in text for token in ("proposal", "企劃書", "提案")):
        return "proposal"
    if any(
        token in text
        for token in (
            "work report",
            "business",
            "executive summary",
            "recommendation",
            "client report",
            "工作報告",
            "商業報告",
        )
    ):
        return "business_report"
    if "hybrid" in text or "custom" in text or "自訂" in text:
        return "custom"
    # "A short report on the library survey for the student council" fell to the
    # default below and asked a student for keywords, a correspondence address
    # and a 180-word abstract.
    if "short report" in text or "brief report" in text or "簡短報告" in text or "短報告" in text:
        return "custom"
    # Every profile already declares the words people use for it, and until now
    # nothing read them: the cascade above was hand-written, so a prompt saying
    # 回測報告 fell past all of it and became an academic paper — abstract,
    # introduction, discussion, references, for a table of exit rules. Aliases
    # are consulted last so the tuned precedence above is untouched, and the
    # longest alias wins so 商業報告 does not lose to business.
    matches = [
        (len(alias), profile.profile_id)
        for profile in PROFILE_REGISTRY.values()
        for alias in profile.aliases
        if alias.lower() in text
    ]
    if matches:
        return max(matches)[1]
    return "academic_paper"


def get_profile(profile_id: str | None = None) -> ReportProfile:
    normalized = normalize_profile_id(profile_id) or "academic_paper"
    if normalized not in PROFILE_REGISTRY:
        raise ValueError(f"Unknown report_profile={profile_id!r}. Known profiles: {list(PROFILE_REGISTRY)}")
    return PROFILE_REGISTRY[normalized]


def select_reference_template_mode(profile_id: str, user_prompt: str, requested_mode: str | None = None) -> str:
    if requested_mode:
        return requested_mode
    profile = get_profile(profile_id)
    text = (user_prompt or "").casefold()
    if any(marker.casefold() in text for marker in profile.reference_template.fixed_template_prompt_markers):
        return "fixed_template"
    return profile.reference_template.default_mode
