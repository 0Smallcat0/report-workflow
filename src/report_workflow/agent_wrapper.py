"""Agent wrapper entry points for the controlled report workflow.

Step 1: start_report        -> Prepare deterministic artifacts + task briefs
Controlled: get_next_action / submit_action
Optional: lint_agent_artifacts   -> Read-only artifact shape and ID lint report
Publish: publish_report -> Full validate + render pipeline

The controlled harness is the recommended public surface for staged authoring.
Legacy direct submit helpers remain for compatibility, but skill docs should
route agents through submit_action.
"""

import json
from pathlib import Path

from report_workflow.run_workflow import (
    prepare_workflow,
    validate_workflow,
    render_workflow,
    validate_step_claim_matrix,
    validate_step_outline,
    validate_step_drafts,
)
from report_workflow.errors import AgentWorkRequired, QAHardBlockError
from report_workflow.source_citation import normalize_citation
from report_workflow.source_selection import normalize_selection
from report_workflow.state import ReportState, run_dir_for
from report_workflow.runtime_support import load_jsonl
from report_workflow.artifact_contract import remap_evidence_ids
from report_workflow.artifact_lint import lint_agent_artifacts as run_artifact_lint
from report_workflow.automation_harness import (
    get_controlled_next_action as _get_controlled_next_action,
    load_or_create_manifest,
    run_controlled_stage,
)
from report_workflow.engineering_audit import run_engineering_audit as run_engineering_lab_audit
from report_workflow.config import load_config
from report_workflow.nodes.qa_gate import MIN_DISTINCT_EVIDENCE, count_distinct_evidence
from report_workflow.policies import get_policy
from report_workflow.language import CJK_RE
from report_workflow.preflight import discover_features, check_preflight
from report_workflow.preflight_decisions import (
    evaluate_preflight_start,
    feature_flags_from_decisions,
    enabled_feature_ids,
    optional_preflight_decision_shape,
    pending_preflight_installs,
    required_preflight_decision_shape,
)

VALID_SOURCE_FILE_ROLES = {"source_data", "base_document"}


def _parse_source_file_string(value: str) -> tuple[str, str]:
    """Parse an optional PATH:ROLE suffix without breaking Windows paths."""
    if value.rsplit(":", 1)[-1] in VALID_SOURCE_FILE_ROLES:
        path, role = value.rsplit(":", 1)
        return path.strip(), role
    return value, "source_data"


def _normalize_source_files(source_files: list[str | dict]) -> tuple[list[str], dict[str, str]]:
    """Normalize legacy and structured agent-skill source file inputs.

    Supported forms:
      - "path/to/source.pdf"
      - "path/to/base.docx:base_document"
      - {"path": "path/to/base.docx", "role": "base_document"}
    """
    normalized_files: list[str] = []
    artifact_role_map: dict[str, str] = {}
    # Attaching the same file twice is a routine slip — a double drag-select,
    # or the same document reached by two paths. Each copy used to become its
    # own source with its own ids, so every row of a CSV appeared three times
    # over. That is not only noise: the evidence-count threshold in QA_GATE
    # counts entries, so duplicates can carry a thin source set past a bar it
    # should not clear. Only an identical resolved path is treated as a
    # duplicate; two files that merely share a name may well be different.
    seen_paths: dict[str, tuple[int, str]] = {}

    for index, item in enumerate(source_files or []):
        if isinstance(item, str):
            path, role = _parse_source_file_string(item)
        elif isinstance(item, dict):
            path = str(item.get("path") or item.get("file_path") or "").strip()
            role = str(
                item.get("role")
                or item.get("artifact_role")
                or item.get("source_role")
                or "source_data"
            ).strip()
        else:
            raise ValueError(
                f"source_files[{index}] must be a string or object with path/role"
            )

        if not path:
            raise ValueError(f"source_files[{index}] is missing a path")
        if role not in VALID_SOURCE_FILE_ROLES:
            raise ValueError(
                f"source_files[{index}] has invalid role {role!r}; "
                f"expected one of {sorted(VALID_SOURCE_FILE_ROLES)}"
            )

        try:
            resolved = str(Path(path).expanduser().resolve())
        except OSError:
            resolved = path

        previous = seen_paths.get(resolved)
        if previous is not None:
            previous_index, previous_role = previous
            if previous_role != role:
                raise ValueError(
                    f"source_files[{index}] repeats {Path(path).name} with role "
                    f"{role!r}, but source_files[{previous_index}] already gave it "
                    f"role {previous_role!r}; one file cannot serve two roles"
                )
            continue
        seen_paths[resolved] = (index, role)

        normalized_files.append(path)
        artifact_role_map[path] = role
        artifact_role_map[str(Path(path).name)] = role
        artifact_role_map[resolved] = role

    return normalized_files, artifact_role_map


def _source_citation_map(source_files: list[str | dict]) -> dict[str, dict]:
    """Declared bibliographic metadata, keyed the way artifact roles are.

    ``{"path": ..., "role": "source_data", "citation": {"author": ...}}`` says
    who published the file's content. Keys are the path as given, the file
    name and the resolved path, so CORPUS_BUILD finds it however the path was
    written. A citation that cannot be formatted without inventing a field is
    refused here, at prepare time, rather than surfacing as a malformed
    reference list after drafting.
    """
    citations: dict[str, dict] = {}
    for index, item in enumerate(source_files or []):
        if not isinstance(item, dict) or item.get("citation") is None:
            continue
        path = str(item.get("path") or item.get("file_path") or "").strip()
        citation = normalize_citation(item.get("citation"), f"source_files[{index}].citation")
        if not path or not citation:
            continue
        try:
            resolved = str(Path(path).expanduser().resolve())
        except OSError:
            resolved = path
        previous = citations.get(resolved)
        if previous is not None and previous != citation:
            raise ValueError(
                f"source_files[{index}] repeats {Path(path).name} with a different "
                "citation; one file has one publication record"
            )
        for key in (path, str(Path(path).name), resolved):
            citations[key] = citation
    return citations


def _source_selection_map(source_files: list[str | dict]) -> dict[str, dict]:
    """The ``pages``/``lines``/``rows`` each source entry names, keyed like roles."""
    selections: dict[str, dict] = {}
    for index, item in enumerate(source_files or []):
        if not isinstance(item, dict):
            continue
        selection = normalize_selection(item, f"source_files[{index}]")
        path = str(item.get("path") or item.get("file_path") or "").strip()
        if not selection or not path:
            continue
        try:
            resolved = str(Path(path).expanduser().resolve())
        except OSError:
            resolved = path
        for key in (path, str(Path(path).name), resolved):
            selections[key] = selection
    return selections


def check_setup() -> dict:
    """Pre-flight environment check; call BEFORE start_report.

    Returns:
      - ``pending_installs``: dependencies the agent should install (with user consent).
        The agent MUST ask the user before running any install command.
        After installing, re-run ``check_environment()`` to verify.
      - ``agent_should_ask_user``: optional features to ask the user about.
        Some require additional user input (API keys, notebook URLs).
      - ``message``: human-readable summary of the entire setup state.

    Workflow:
      1. Agent calls check_environment()
      2. If pending_installs is non-empty, show user, ask to install, run commands
      3. Re-run check_environment() to verify installs succeeded
      4. Read agent_should_ask_user, ask user about features, collect inputs
      5. Call start_report with the user's chosen flags
    """
    try:
        cfg = load_config()
        preflight = check_preflight()
        discovery = discover_features(
            enable_research=cfg.enable_research,
            enable_notebook_sync=cfg.enable_notebook_sync,
        )

        ask_user = discovery.agent_should_ask_user
        features_dict = discovery.as_dict()

        pending_installs = pending_preflight_installs(preflight, discovery)

        lines = ["Report Workflow setup check"]
        if not preflight.ok:
            lines.append("Missing required Python packages: " + ", ".join(preflight.missing_packages))
        else:
            lines.append("Core Python dependencies are available.")

        installable = [p for p in pending_installs if p["auto_installable"]]
        manual_only = [p for p in pending_installs if not p["auto_installable"]]
        if installable or manual_only:
            lines.append("")
            lines.append("Pending dependencies:")
            for i, inst in enumerate(installable, 1):
                lines.append(f"  {i}. [{inst['severity']}] {inst['name']}")
                lines.append(f"     {inst['description']}")
                lines.append(f"     Command: {inst['command']}")
            for inst in manual_only:
                lines.append(f"  [manual] {inst['name']}: {inst['description']}")
                lines.append(f"     Command: {inst['command']}")
        else:
            lines.append("No dependency installs are pending.")

        lines.append("")
        if ask_user:
            lines.append("Optional feature decisions:")
            for i, item in enumerate(ask_user, 1):
                lines.append(f"  {i}. {item['question']}")
                for inp in item.get("requires_user_input", []):
                    lines.append(f"        - {inp['hint']}")
                    if "example" in inp:
                        lines.append(f"          Example: {inp['example']}")
                for cmd in item.get("setup_commands", []):
                    lines.append(f"     Setup: {cmd}")
                if item.get("ask_every_time"):
                    lines.append("     Ask every time before enabling.")
                lines.append(f"     Action: {item['action']}")
                lines.append("")
        else:
            lines.append("No optional feature decisions are pending.")

        required_shape = required_preflight_decision_shape(
            pending_installs, ask_user, enabled_feature_ids(discovery)
        )
        if not required_shape["install_decisions"] and not required_shape["feature_decisions"]:
            # Everything listed above is optional. Say so: the list reads as
            # a set of questions, and agents asked them before every report.
            lines.append(
                "Nothing above needs the user's answer to start a report: pass "
                "required_preflight_decisions as preflight_decisions. Optional items "
                "left out count as skipped; ask only if the user wants one turned on."
            )

        return {
            "status": "ready" if preflight.ok and not manual_only else (
                "needs_install" if pending_installs else "ready"
            ),
            "message": "\n".join(lines),
            "pending_installs": pending_installs,
            "required_preflight_decisions": required_shape,
            "optional_preflight_decisions": optional_preflight_decision_shape(
                pending_installs, ask_user
            ),
            "feature_discovery": features_dict,
            "config_summary": cfg.as_env_summary(),
            "agent_should_ask_user": ask_user,
            "preflight": preflight.as_dict(),
        }
    except Exception as e:
        return {"status": "failed", "error": str(e)}


def _earlier_runs_of_same_report(state) -> list[tuple[str, str]]:
    """(job_id, run_dir) of other runs with the same folder slug next to this one."""
    try:
        run_dir = run_dir_for(state)
    except Exception:
        return []
    slug, sep, _job = run_dir.name.rpartition("--")
    if not sep:
        return []
    found = []
    for sibling in sorted(run_dir.parent.glob(f"{slug}--run_*")):
        if sibling == run_dir or not sibling.is_dir():
            continue
        found.append((sibling.name.rpartition("--")[2], str(sibling)))
    return found


def start_report_task(
    prompt: str,
    source_files: list[str | dict],
    output_dir: str | None = None,
    report_profile: str | None = None,
    task_intent: str = "new_draft",
    title: str | None = None,
    author_block: str | None = None,
    affiliation_block: str | None = None,
    correspondence: str | None = None,
    keywords: list[str] | None = None,
    template_fields: dict | None = None,
    project_identity: dict | None = None,
    enable_research: bool | None = None,
    enable_notebook_sync: bool | None = None,
    notebooklm_notebook_id: str | None = None,
    notebooklm_storage_path: str | None = None,
    reference_docx: str | None = None,
    preflight_confirmed: bool = False,
    preflight_decisions: dict | None = None,
    allow_degraded_render: bool = False,
    source_citation_columns: list[str] | None = None,
    cjk_font: str | None = None,
    cjk_bold_font: str | None = None,
    toc: bool | None = None,
    references: bool | None = None,
    title_break: bool | None = None,
) -> dict:
    """Step 1: Start the report generation workflow.

    Creates deterministic artifacts (evidence ledger, blueprint) and
    generates task briefs for the Agent to complete.

    **Required**: Call ``check_environment()`` first to verify dependencies
    and ask the user about optional features. ``preflight_confirmed=True``
    is not sufficient on its own; pass ``preflight_decisions`` with an
    explicit record of the user's install and feature choices.

    Configuration is loaded from multiple sources (highest priority wins):
      1. Function parameters passed here
      2. Environment variables
      3. .env file in project root
      4. workflow_config.yaml in project root
    """
    try:
        normalized_source_files, artifact_role_map = _normalize_source_files(source_files)
        source_citations = _source_citation_map(source_files)
        source_selections = _source_selection_map(source_files)

        # The user's recorded decision is the flag. Requiring a second,
        # parallel enable_* argument meant an approval could be recorded and
        # still refused — "feature 'web_research' was approved by the user,
        # but the matching enable_* flag was not set" — and over MCP there was
        # no argument to set, so an approved feature could not be turned on at
        # all. An explicit enable_* passed by the caller still wins, for a
        # caller that wants to override what was recorded.
        enable_research, enable_notebook_sync = feature_flags_from_decisions(
            preflight_decisions, enable_research, enable_notebook_sync
        )

        # ---- Load merged configuration ----
        cfg = load_config(
            enable_research=enable_research,
            enable_notebook_sync=enable_notebook_sync,
            notebooklm_notebook_id=notebooklm_notebook_id,
            notebooklm_storage_path=notebooklm_storage_path,
        )

        preflight = check_preflight()
        discovery = discover_features(
            enable_research=cfg.enable_research,
            enable_notebook_sync=cfg.enable_notebook_sync,
            language="zh" if CJK_RE.search(prompt or "") else "en",
        )
        readiness = evaluate_preflight_start(
            preflight=preflight,
            discovery=discovery,
            cfg=cfg,
            preflight_decisions=preflight_decisions,
            preflight_confirmed=preflight_confirmed,
            allow_degraded_render=allow_degraded_render,
        )
        if not readiness["ready"]:
            return {
                "status": "needs_user_decision",
                "message": readiness["message"],
                "pending_installs": readiness.get("pending_installs", []),
                "agent_should_ask_user": readiness.get("agent_should_ask_user", []),
                "decision_issues": readiness.get("decision_issues", []),
                "required_preflight_decisions": readiness.get("required_preflight_decisions", {}),
                "feature_discovery": discovery.as_dict(),
                "config_summary": cfg.as_env_summary(),
                "preflight": preflight.as_dict(),
            }

        state = prepare_workflow(
            prompt,
            normalized_source_files,
            output_dir,
            report_profile=report_profile,
            intent=task_intent,
            artifact_role_map=artifact_role_map,
            source_citation_columns=source_citation_columns,
            cjk_font=cjk_font,
            cjk_bold_font=cjk_bold_font,
            toc=toc,
            references=references,
            title_break=title_break,
            source_citations=source_citations,
            source_selections=source_selections,
            front_matter={
                key: value for key, value in {
                    "title": title,
                    "author_block": author_block,
                    "affiliation_block": affiliation_block,
                    "correspondence": correspondence,
                    "keywords": keywords,
                    "template_fields": template_fields,
                }.items()
                if value
            },
            project_identity=project_identity,
            reference_docx=reference_docx,
            enable_research=cfg.enable_research,
            enable_notebook_sync=cfg.enable_notebook_sync,
            notebooklm_notebook_id=cfg.notebooklm_notebook_id,
            notebooklm_storage_path=cfg.notebooklm_storage_path,
        )

        warnings = list(state.runtime.get("warnings", []))
        earlier_runs = _earlier_runs_of_same_report(state)
        if earlier_runs:
            # 37-23 called start_report twice and got a second run beside the
            # first with no word about it; the stray folder was found later. A
            # second run may be intended, so it is not refused.
            warnings.append(
                "this output_dir already holds a run of the same report: "
                + ", ".join(f"{job} ({path})" for job, path in earlier_runs)
                + f". This call started a new run, {state.job_id}. To continue the "
                "earlier one, pass its job_id to get_next_action; if this one was "
                "started by mistake, remove its folder: " + str(run_dir_for(state))
            )
        blueprint_sections = (state.plan.get("blueprint") or {}).get("sections") or {}
        untitled = (
            not str(title or "").strip()
            and task_intent == "new_draft"
            and "cover" not in blueprint_sections
        )
        if untitled:
            # Nothing else carries a title for these profiles: the document
            # opened on its table of contents and every QA summary said pass.
            warnings.append(
                "no title was given, so the delivered document will have no title. "
                "Start again with title=\"...\" (prepare is cheap; nothing is written yet)."
            )
        missing_front_matter = []
        if task_intent == "new_draft" and get_policy(state.spec.get("report_profile", "")).front_matter.required:
            given = {
                "title": title, "author_block": author_block,
                "affiliation_block": affiliation_block, "correspondence": correspondence,
                "keywords": keywords,
            }
            missing_front_matter = [
                "keywords (4-6 of them)" if field == "keywords" else field
                for field, value in given.items() if not str(value or "").strip()
            ]
        if missing_front_matter:
            # METADATA_GATE refuses to render without these, and only
            # start_report sets them: found at publish, the cure was a new run.
            warnings.append(
                f"{state.spec.get('report_profile')} will not publish without "
                f"{', '.join(missing_front_matter)}; ask the user for them and put them in "
                "outline.json as \"front_matter\": {...} (or start again with them as "
                "start_report arguments)."
            )
        # A six-line facts.txt is one ledger entry, and QA_GATE refuses an
        # academic paper built on fewer than five: found at publish, after
        # everything was written, with no authoring that could cure it.
        thin_sources = ""
        if get_policy(state.spec.get("report_profile", "")).claim.primary_source_required:
            distinct = count_distinct_evidence(state.sources.get("evidence_ledger_path", ""))
            if distinct < MIN_DISTINCT_EVIDENCE:
                thin_sources = (
                    f"{state.spec.get('report_profile')} needs at least {MIN_DISTINCT_EVIDENCE} evidence "
                    f"entries and these sources give {distinct}, so this run cannot publish however it is "
                    'written. Start again with report_profile="custom", or with more sources '
                    "(in a text file, a blank line between two facts makes them two entries)."
                )
                warnings.append(thin_sources)
        controlled_action = None
        if state.status == "awaiting_agent_artifacts":
            _controlled_state, controlled_run_dir, _manifest = load_or_create_manifest(
                state.job_id,
                workspace_root=state.output.get("workspace_root"),
            )
            controlled_action = _get_controlled_next_action(
                state.job_id,
                workspace_root=state.output.get("workspace_root"),
            )

        if state.status == "awaiting_agent_artifacts":
            # Build message with feature status so the agent cannot miss it.
            msg_lines = [
                "Agent work required. Read task briefs at: "
                + str(Path(state.runtime.get("agent_tasks_dir") or (run_dir_for(state) / "agent_tasks"))),
                "",
                "Recommended controlled workflow:",
                "  1. Call get_next_action to get the current stage and allowed write paths",
                "  2. Write only those allowed paths, then call submit_action",
                "  3. Repeat until status is completed",
                "",
            ]

            # A run written outside the repository cannot be found again from
            # the job id alone, and every later call fails with "No local
            # workflow run found" until the caller guesses this argument. Hand
            # it back next to the job id that needs it.
            workspace_root = str(state.output.get("workspace_root") or "").strip()
            if workspace_root:
                msg_lines.extend([
                    "This run is outside the default workspace. Pass "
                    f'workspace_root="{workspace_root}" to get_next_action, '
                    "submit_action, and publish_report.",
                    "",
                ])

            if earlier_runs:
                msg_lines.extend([
                    "A run of the same report already exists in this output_dir: "
                    + ", ".join(job for job, _path in earlier_runs)
                    + f". This is a new run ({state.job_id}); see warnings.",
                    "",
                ])
            if missing_front_matter:
                msg_lines.extend([
                    f"This profile will not publish without {', '.join(missing_front_matter)}. "
                    'Ask the user for them and add "front_matter" to outline.json.',
                    "",
                ])
            if thin_sources:
                msg_lines.extend([thin_sources, ""])
            if untitled:
                msg_lines.extend([
                    "No title was given: the document will have none. Start again "
                    'with title="..." before writing anything.',
                    "",
                ])

            # Embed active features in message
            active = [f for f in discovery.features if f.enabled and f.ready]
            inactive_ready = [f for f in discovery.features if not f.enabled and f.ready]

            if active:
                msg_lines.append("Active optional features: " + ", ".join(f.name for f in active))
            if inactive_ready:
                msg_lines.append(
                    "Optional features available but disabled: "
                    + ", ".join(f.name for f in inactive_ready)
                )

            result = {
                "status": "awaiting_agent_artifacts",
                "job_id": state.job_id,
                "workspace_root": workspace_root or None,
                "message": "\n".join(msg_lines),
                "controlled_next_action": controlled_action,
                "harness_manifest_path": (
                    controlled_action.get("harness_manifest_path")
                    if isinstance(controlled_action, dict)
                    else str(controlled_run_dir / "harness_manifest.json")
                ),
                "feature_discovery": discovery.as_dict(),
                "config_summary": cfg.as_env_summary(),
            }
            if warnings:
                result["warnings"] = warnings
            return result

        result = {
            "status": state.status,
            "job_id": state.job_id,
            "message": "Workflow completed successfully.",
            "feature_discovery": discovery.as_dict(),
            "config_summary": cfg.as_env_summary(),
        }
        if warnings:
            result["warnings"] = warnings
        return result
    except Exception as e:
        return {"status": "failed", "error": str(e)}



def submit_claim_matrix(job_id: str, workspace_root: str | None = None) -> dict:
    """Step 2: Validate the Agent-authored claim_matrix.json.

    Call this after creating claim_matrix.json in the agent_tasks directory.
    This validates structure and evidence linkage, then checkpoints.
    """
    try:
        state = validate_step_claim_matrix(job_id, workspace_root=workspace_root)
        return {
            "status": state.status,
            "job_id": state.job_id,
            "message": (
                "Step 1/3 complete: claim_matrix.json validated.\n"
                "Next: Create outline.json and call submit_action."
            ),
        }
    except AgentWorkRequired as e:
        return {
            "status": "validation_failed",
            "job_id": job_id,
            "message": "claim_matrix.json is missing or incomplete.",
            "missing_artifacts": e.missing_artifacts,
        }
    except QAHardBlockError as e:
        return {
            "status": "validation_failed",
            "job_id": job_id,
            "message": "claim_matrix.json validation failed. Revise and resubmit.",
            "error_details": str(e),
        }
    except Exception as e:
        return {"status": "failed", "error": str(e)}


def submit_outline(job_id: str, workspace_root: str | None = None) -> dict:
    """Step 3: Validate the Agent-authored outline.json.

    Call this after creating outline.json. Requires claim_matrix to be validated first.
    """
    try:
        state = validate_step_outline(job_id, workspace_root=workspace_root)
        return {
            "status": state.status,
            "job_id": state.job_id,
            "message": (
                "Step 2/3 complete: outline.json validated.\n"
                "Next: Create structured_drafts.json or section_drafts/*.md + sentence_map.jsonl, "
                "then call submit_action."
            ),
        }
    except AgentWorkRequired as e:
        return {
            "status": "validation_failed",
            "job_id": job_id,
            "message": "outline.json is missing or incomplete.",
            "missing_artifacts": e.missing_artifacts,
        }
    except QAHardBlockError as e:
        return {
            "status": "validation_failed",
            "job_id": job_id,
            "message": "outline.json validation failed. Revise and resubmit.",
            "error_details": str(e),
        }
    except Exception as e:
        return {"status": "failed", "error": str(e)}


def submit_drafts(job_id: str, workspace_root: str | None = None) -> dict:
    """Step 4: Validate structured_drafts or canonical draft artifacts.

    Call this after creating structured_drafts.json, or all section draft files
    and sentence_map.jsonl.
    Requires both claim_matrix and outline to be validated first.
    """
    try:
        state = validate_step_drafts(job_id, workspace_root=workspace_root)
        return {
            "status": state.status,
            "job_id": state.job_id,
            "message": (
                "Step 3/3 complete: section drafts validated.\n"
                "All artifacts ready. Call publish_report to render."
            ),
        }
    except AgentWorkRequired as e:
        return {
            "status": "validation_failed",
            "job_id": job_id,
            "message": "structured_drafts.json or section drafts/sentence_map are missing.",
            "missing_artifacts": e.missing_artifacts,
        }
    except QAHardBlockError as e:
        return {
            "status": "validation_failed",
            "job_id": job_id,
            "message": "Section draft validation failed. Revise and resubmit.",
            "error_details": str(e),
        }
    except Exception as e:
        return {"status": "failed", "error": str(e)}


def lint_agent_artifacts(job_id: str, workspace_root: str | None = None) -> dict:
    """Read-only lint of agent-authored artifacts before full validation."""
    try:
        state = ReportState.resume(job_id, workspace_root=workspace_root)
        report = run_artifact_lint(state)
        errors = [issue for issue in report.get("issues", []) if issue.get("severity") == "error"]
        return {
            "status": "ok" if report.get("error_count", 0) == 0 else "issues_found",
            "job_id": job_id,
            # The harness repeats error_details as the reason a stage failed;
            # without it a lint failure arrived with an empty reason.
            "error_details": "; ".join(
                f"{issue.get('artifact')} {issue.get('json_path')}: {issue.get('message')}"
                for issue in errors[:5]
            ),
            "report_path": report.get("report_path", ""),
            "issue_count": report.get("issue_count", 0),
            "error_count": report.get("error_count", 0),
            "warning_count": report.get("warning_count", 0),
            "issues": report.get("issues", []),
        }
    except Exception as e:
        return {"status": "failed", "error": str(e)}


def run_engineering_audit(job_id: str, workspace_root: str | None = None) -> dict:
    """Read-only engineering lab unit/calculation audit."""
    try:
        state = ReportState.resume(job_id, workspace_root=workspace_root)
        report = run_engineering_lab_audit(state)
        return {
            "status": "ok" if report.get("warning_count", 0) == 0 else "review_recommended",
            "job_id": job_id,
            "report_path": report.get("report_path", ""),
            "measurement_count": report.get("measurement_count", 0),
            "table_evidence_count": report.get("table_evidence_count", 0),
            "calculation_count": report.get("calculation_count", 0),
            "issue_count": report.get("issue_count", 0),
            "warning_count": report.get("warning_count", 0),
            "info_count": report.get("info_count", 0),
            "issues": report.get("issues", []),
        }
    except Exception as e:
        return {"status": "failed", "error": str(e)}


def submit_and_publish_report(
    job_id: str,
    workspace_root: str | None = None,
    reference_docx: str | None = None,
) -> dict:
    """Step 5: Run full validation pipeline and render the final DOCX.

    This can be called after all 3 steps, or directly after start_report
    if the Agent created all artifacts in one shot (legacy 2-step mode).

    Args:
        reference_docx: optional user-supplied .docx template; the rendered
            document follows its styles, margins, and header/footer.
    """
    try:
        state = validate_workflow(job_id, workspace_root=workspace_root)
        state = render_workflow(
            job_id, workspace_root=workspace_root, reference_docx=reference_docx
        )
        warnings = state.runtime.get("warnings", [])
        result = {
            "status": state.status,
            "job_id": state.job_id,
            "final_docx_path": state.output.get("final_docx_path", ""),
            "published_report_path": state.output.get("published_report_path", ""),
            "workflow_success": bool(state.output.get("workflow_success") and state.status == "completed"),
            "renderer_used": state.output.get("renderer_used", "unknown"),
            "post_render_layout_manifest_path": state.output.get("post_render_layout_manifest_path", ""),
            "final_qa_summary_path": state.output.get("final_qa_summary_path", ""),
            "final_qa_summary_md_path": state.output.get("final_qa_summary_md_path", ""),
            "figure_visual_quality_report_path": state.output.get("figure_visual_quality_report_path", ""),
            "template_style_map_path": state.output.get("template_style_map_path", ""),
            "template_style_map_md_path": state.output.get("template_style_map_md_path", ""),
            "template_field_fill_report_path": state.output.get("template_field_fill_report_path", ""),
            "template_field_fill_report_md_path": state.output.get("template_field_fill_report_md_path", ""),
            "message": "Report validation passed and DOCX successfully rendered!",
        }
        if warnings:
            result["warnings"] = warnings
        return result
    except AgentWorkRequired as e:
        return {
            "status": "validation_failed",
            "job_id": job_id,
            "message": (
                "Missing agent artifacts. You must create all required files before submitting.\n"
                "Use get_next_action, write only the allowed paths, "
                "then call submit_action."
            ),
            "missing_artifacts": e.missing_artifacts,
        }
    except QAHardBlockError as e:
        run_dir = run_dir_for(job_id, workspace_root=workspace_root)
        rendered_docx = run_dir / "rendered_report.docx"
        return {
            "status": "validation_failed",
            "job_id": job_id,
            "message": "QA Gates Failed. Revise your artifacts and submit again.",
            # Which file to open was not in the answer. get_next_action still
            # reports the publish stage, whose write scope is empty, so an
            # author reading it concluded nothing was legally editable;
            # submit_action is what routes the failure back to the stage that
            # owns the fix and returns allowed_repair_paths. That was
            # discoverable only by guessing.
            "next_step": (
                f"Fix the artifacts the error names, then call submit_action(job_id=\"{job_id}\"): "
                "it re-opens the run at the earliest stage that owns a changed file and "
                "re-validates from there. Calling submit_action before editing instead "
                "routes the failure and returns allowed_repair_paths, which cover every "
                "authoring stage from that one onward."
            ),
            "error_details": str(e),
            "rendered_but_not_publishable": rendered_docx.exists(),
            "not_final_deliverable": rendered_docx.exists(),
            "rendered_docx_path": str(rendered_docx) if rendered_docx.exists() else "",
        }
    except Exception as e:
        run_dir = run_dir_for(job_id, workspace_root=workspace_root)
        rendered_docx = run_dir / "rendered_report.docx"
        return {
            "status": "failed",
            "error": str(e),
            "rendered_but_not_publishable": rendered_docx.exists(),
            "not_final_deliverable": rendered_docx.exists(),
            "rendered_docx_path": str(rendered_docx) if rendered_docx.exists() else "",
        }


#: Artifacts an author writes that carry a contract stamped against the
#: evidence ledger. Listed here rather than globbed so a file the pipeline
#: generates is never rewritten by this path.
_CONTRACT_STAMPED_ARTIFACTS = (
    "claim_matrix.json",
    "outline.json",
    "structured_drafts.json",
    "sentence_map.jsonl",
    "revision_plan.json",
)


def _restamp_author_artifacts(state, run_dir) -> list[str]:
    """Point already-accepted artifacts at the ledger that now exists.

    Registering a statistic appends to the ledger, and the ledger's hash is
    what every stamped artifact was checked against — so the act of making one
    more figure citable invalidated the claim matrix that cited the others. The
    author was then told to run `remap-evidence --from-job <old>`, which is
    advice for a different situation entirely: there is no old job here, the
    evidence they added is their own, from this run, minutes ago.

    Nothing about the artifact's content is stale. Only the hash moved, and it
    moved because the pipeline was asked to do its job. So the stamp is
    refreshed and the harness is told the refreshed file is the accepted one.

    A stamp naming a *different* job is left alone: that one really is a
    foreign artifact, and remapping is the right answer for it.
    """
    from report_workflow.artifact_contract import (
        load_artifact_contract,
        make_artifact_contract,
        write_artifact_contract,
    )
    from report_workflow.automation_harness import (
        _snapshot_author_owned,
        resync_author_artifact_hashes,
    )
    from report_workflow.nodes.agent_tasks import write_agent_task_briefs

    before = _snapshot_author_owned(run_dir)
    contract = make_artifact_contract(state)
    rewritten: list[str] = []
    for name in _CONTRACT_STAMPED_ARTIFACTS:
        path = run_dir / name
        if not path.exists():
            continue
        try:
            existing = load_artifact_contract(path)
        except Exception:
            continue
        if not existing or existing.get("job_id") != contract.get("job_id"):
            continue
        if existing == contract:
            continue
        try:
            write_artifact_contract(path, contract)
        except Exception:
            continue
        rewritten.append(name)

    # The briefs quote the derived statistics and carry the contract the author
    # is told to copy. Left alone they said "Registered by request: none yet"
    # after twenty-one registrations, and handed out a ledger hash two calls
    # out of date — so the tool's answer to "what can I cite" was a snapshot
    # from before the author asked for anything.
    try:
        write_agent_task_briefs(state)
    except Exception:
        pass

    after = _snapshot_author_owned(run_dir)
    touched = sorted({
        *rewritten,
        *(
            path for path, digest in after.items()
            if digest is not None and before.get(path) != digest
        ),
    })
    if touched:
        resync_author_artifact_hashes(run_dir, touched)
    return rewritten


def register_derived_evidence(
    job_id: str,
    derivations: list[dict],
    workspace_root: str | None = None,
) -> dict:
    """Make a statistic over the source rows citable.

    A ledger of one row per record cannot answer "how many listings are in
    this category", "what is the median price", "how concentrated are the
    brands" — and a claim needing one of those had no evidence id to cite, so
    the sentence went unwritten. Register the derivation and the pipeline
    computes it from the rows; the returned ``evidence_id`` is what to put in
    ``[CITE:]``.

    One request can return a whole table. A six-band price breakdown with
    three columns is one registration, not eighteen; a real run registered 117
    scalar derivations to produce three tables, which is the shape of the
    request costing more than the analysis.

    A scalar derivation is::

        {"id": "photo_count",          # yours; the evidence id is E_D_<id>
         "source": "products.csv",     # file name, or omit for the only table
         "rows": "category=攝影",       # optional filter; omit for every row
         "op": "count",                # count sum mean median min max
                                       # distinct share hhi top_share
         "column": "price",            # which column the op reads
         "k": 5,                       # top_share only: CR-k
         "of": "*",                    # share only: the denominator selection
         "label": "攝影類商品數",        # how the evidence line names it
         "expect": 243}                # optional check, never an input

    A grouped one returns a grid — one row per group, one column per measure —
    and registers as a single evidence entry that a ``[TABLE:<id>]`` marker can
    place in the document::

        {"id": "price_band_reliability",
         "source": "products.csv",
         "group_by": {"column": "price",            # categorical: omit buckets
                      "buckets": [0, 30, 50, 100],  # numeric: yours to choose
                      "label": "Price band"},
         "measures": [{"op": "count"},
                      {"op": "mean", "column": "rating"},
                      {"op": "share", "rows": "rating < 4"}]}

    Bucket edges are never guessed. Where a price axis is cut is an analytical
    judgement, and a tool that picks the bands is wrong in a way the reader
    cannot see.

    ``source`` also takes two files with a ``join``, which is the only way to
    reach a finding neither file states on its own::

        {"id": "band_review_rating",
         "source": ["reviews.csv", "products.csv"],
         "join": {"on": "asin", "how": "inner"},
         "group_by": {"column": "price", "buckets": [0, 30, 50, 100]},
         "measures": [{"op": "mean", "column": "review_rating"}]}

    Rows that find no partner are counted and reported in the evidence text,
    and a column name present on both sides is renamed rather than overwritten.

    ``ratio`` and ``pp_diff`` compare two figures already computed, so an
    argument can state a multiple or a gap in percentage points and cite it.
    Two input forms. Reading two rows out of a table registered earlier — the
    commonest shape, and the one that costs nothing extra::

        {"id": "premium_vs_budget_reviews",
         "op": "ratio",
         "source": "price_band_reliability",   # id, or E_D_<id>, of the table
         "column": "Listings",                 # which measure column to read
         "numerator_group": "200-500",         # row labels from that table
         "denominator_group": "0-30",
         "decimals": 1}

    Or naming two registered derivations, which is what a comparison across
    files or across statistics needs::

        {"id": "photo_share_of_catalogue",
         "op": "ratio",
         "numerator": "photo_count",
         "denominator": "listing_count"}

    ``pp_diff`` is ``numerator - denominator`` and takes two percentages;
    ``ratio`` is ``numerator / denominator`` and is recorded without a unit.
    Both read figures produced *earlier in the same call*, so order matters.

    ``formula`` is a calculation the report makes. The expression is the
    author's; every operand is read — one cell of a source, an earlier
    derivation, or one cell of an earlier table — and the value is computed::

        {"id": "bev_production", "op": "formula",
         "expr": "body + kwh * factor / 1000", "unit": "t CO2e", "decimals": 1,
         "inputs": {"body": {"source": "parameters.csv", "rows": "name=body", "column": "value"},
                    "kwh": "battery_kwh",                       # a derivation id
                    "factor": {"table": "factors", "column": "kg/kWh", "row": "China"}}}

    With ``source``, ``row_label`` and ``formulas`` (``[{"label", "expr",
    "unit"}]``) the formulas run over every row of that table, names resolving
    to ``inputs`` first and the row's columns second, and one table is
    registered. A bare number is refused as an input, an undeclared name or an
    unused input is refused, and only ``+ - * / **`` and parentheses run.

    ``decimals`` pins how many decimal places the figure is rounded to before
    it is recorded, and the evidence then states exactly that many. Use it when
    a claim needs "3.53%": the content check refuses a claim carrying more
    places than its evidence, and declaring the places is how the rounded
    figure becomes the one that exists.

    ``expect`` does not set the value. It is compared against what the rows
    actually produce, and a disagreement is reported rather than published.
    """
    try:
        from report_workflow.nodes.derived_evidence import (
            DERIVED_EVIDENCE_FILE,
            apply_derived_evidence,
            load_requests,
        )

        state = ReportState.resume(job_id, workspace_root=workspace_root)
        run_dir = run_dir_for(job_id, workspace_root=workspace_root)
        run_dir.mkdir(parents=True, exist_ok=True)

        # Registering again replaces the entry with the same id and leaves the
        # rest alone: an author refining one figure must not silently lose the
        # others they already cited. A replaced entry moves to where this call
        # puts it, because comparisons read figures listed before them: kept
        # at its old position, a ratio first asked for ahead of its table
        # stayed ahead of it however the author reordered the next call.
        previous = load_requests(run_dir)
        submitted = [
            item for item in derivations or []
            if isinstance(item, dict) and str(item.get("id") or "").strip()
        ]
        submitted_ids = {str(item["id"]).strip() for item in submitted}
        merged = [
            item for item in previous if str(item.get("id") or "").strip() not in submitted_ids
        ] + submitted

        def _store(requests: list[dict]) -> None:
            (run_dir / DERIVED_EVIDENCE_FILE).write_text(
                json.dumps({"derivations": requests}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        _store(merged)
        report = apply_derived_evidence(state)
        problems = report["problems"]
        if problems:
            # A derivation that cannot be computed is not registered. Kept on
            # file, it was recomputed at validate time and stopped publish over
            # a figure no sentence cited, from a file no stage lets the author
            # edit. A failed replacement leaves the previous, working version
            # in place, so a figure already cited does not disappear.
            failed = {str(problem.get("id") or "").strip() for problem in problems}
            prior = {str(item.get("id") or "").strip(): item for item in previous}
            kept = []
            for item in merged:
                key = str(item.get("id") or "").strip()
                if key not in failed:
                    kept.append(item)
                elif key in submitted_ids and key in prior:
                    kept.append(prior[key])
            _store(kept)
            retry = apply_derived_evidence(state)
            if retry["problems"]:
                still = {str(problem.get("id") or "").strip() for problem in retry["problems"]}
                _store([item for item in kept if str(item.get("id") or "").strip() not in still])
                retry = apply_derived_evidence(state)
            report = {**retry, "problems": problems}
        restamped = _restamp_author_artifacts(state, run_dir)
        state.checkpoint("DERIVED_EVIDENCE_REGISTERED")
        if problems:
            not_registered = ", ".join(
                sorted({str(problem.get("id") or "<no id>") for problem in problems})
            )
            kept_previous = sorted(failed & submitted_ids & set(prior))
            message = (
                f"Not registered: {not_registered}. Fix the request and register it "
                "again; everything else registered is unchanged and citable."
                + (
                    f" The previous version of {', '.join(kept_previous)} is still registered."
                    if kept_previous else ""
                )
            )
        else:
            message = (
                "Cite these evidence_ids with [CITE:<id>] in the section drafts "
                "and list them in claim_matrix.json."
            )
        return {
            "status": "blocked" if problems else "ok",
            "job_id": job_id,
            "registered": report["computed"],
            "evidence": report["evidence"],
            "problems": problems,
            "restamped_artifacts": restamped,
            "message": message,
        }
    except Exception as e:
        return {"status": "failed", "job_id": job_id, "error": str(e)}


#: Ledger fields query_evidence does not return. ``cross_references`` is a list
#: of sibling ids; a caller asking about one row got a wall of ids it did not
#: ask for, which is the context cost this tool exists to avoid. The ledger
#: file still carries the field for anything that wants it.
_EVIDENCE_QUERY_OMITTED_FIELDS = ("cross_references",)


def _projected_evidence(entry: dict) -> dict:
    return {
        key: value
        for key, value in entry.items()
        if key not in _EVIDENCE_QUERY_OMITTED_FIELDS
    }


def query_evidence(
    job_id: str,
    evidence_ids: list[str] | None = None,
    query: str | None = None,
    offset: int = 0,
    limit: int = 20,
    workspace_root: str | None = None,
) -> dict:
    """Query evidence entries from the evidence ledger.

    Allows the Agent to look up specific evidence entries by ID or browse
    the ledger in pages, without loading the entire JSONL file.

    Args:
        job_id: The job ID from start_report.
        evidence_ids: Optional list of specific evidence_id values to retrieve.
            If provided, offset/limit are ignored.
        offset: Starting index for paginated browsing (default 0).
        limit: Maximum entries to return (default 20, max 50).
    """
    try:
        run_dir = run_dir_for(job_id, workspace_root=workspace_root)
        ledger_path = run_dir / "evidence_ledger.jsonl"

        if not ledger_path.exists():
            return {
                "status": "error",
                "message": f"Evidence ledger not found at {ledger_path}",
            }

        all_entries = [_projected_evidence(row) for row in load_jsonl(str(ledger_path))]
        total = len(all_entries)

        if evidence_ids:
            # Filter by specific IDs
            id_set = set(evidence_ids)
            entries = [e for e in all_entries if e.get("evidence_id") in id_set]
            found_ids = {e.get("evidence_id") for e in entries}
            missing = id_set - found_ids
            return {
                "status": "ok",
                "job_id": job_id,
                "total_entries": total,
                "returned": len(entries),
                "entries": entries,
                "missing_ids": list(missing) if missing else [],
            }
        elif query:
            ranked = _rank_evidence_entries(all_entries, query)
            limit = min(limit, 50)
            page = ranked[offset:offset + limit]
            return {
                "status": "ok",
                "job_id": job_id,
                "total_entries": total,
                "query": query,
                "total_matches": len(ranked),
                "offset": offset,
                "limit": limit,
                "returned": len(page),
                "entries": [entry for _score, entry in page],
                "has_more": (offset + limit) < len(ranked),
            }
        else:
            # Paginated browsing
            limit = min(limit, 50)
            page = all_entries[offset:offset + limit]
            return {
                "status": "ok",
                "job_id": job_id,
                "total_entries": total,
                "offset": offset,
                "limit": limit,
                "returned": len(page),
                "entries": page,
                "has_more": (offset + limit) < total,
            }
    except FileNotFoundError:
        return {
            "status": "error",
            "message": f"No local workflow run found for job {job_id}",
        }
    except Exception as e:
        return {"status": "failed", "error": str(e)}


def _rank_evidence_entries(entries: list[dict], query: str) -> list[tuple[float, dict]]:
    import re
    import unicodedata

    normalized_query = unicodedata.normalize("NFKC", query or "").casefold()
    terms = set(re.findall(r"[a-z0-9_]{2,}", normalized_query))
    cjk_chars = re.findall(r"[\u3400-\u9fff]", normalized_query)
    cjk_bigrams = {
        "".join(cjk_chars[index:index + 2])
        for index in range(max(0, len(cjk_chars) - 1))
    }

    ranked: list[tuple[float, dict]] = []
    for entry in entries:
        haystack = " ".join(
            str(entry.get(key, ""))
            for key in (
                "evidence_id",
                "content",
                "quote",
                "source_file_name",
                "source_role",
                "evidence_type",
            )
        )
        normalized_haystack = unicodedata.normalize("NFKC", haystack).casefold()
        score = 0.0
        score += sum(1.0 for term in terms if term in normalized_haystack)
        score += sum(1.5 for gram in cjk_bigrams if gram in normalized_haystack)
        if normalized_query and normalized_query in normalized_haystack:
            score += 3.0
        if score > 0:
            ranked.append((score, entry))

    ranked.sort(
        key=lambda item: (
            -item[0],
            str(item[1].get("evidence_id", "")),
        )
    )
    return ranked


def remap_agent_artifacts(
    job_id: str,
    previous_job_id: str,
    write: bool = False,
    workspace_root: str | None = None,
    previous_workspace_root: str | None = None,
) -> dict:
    """Bring an earlier run's authored files into this run, with this run's evidence ids.

    With ``write=True`` the author's files missing here are copied from the
    earlier run (under the controlled workflow, only the open stage's), then
    every evidence id and ``_contract`` is rewritten for this run. The earlier
    run is looked for under ``previous_workspace_root``, defaulting to this
    run's ``workspace_root``.
    """
    try:
        if write:
            # The skill's runs are controlled: open the stage manifest first so
            # a later stage's file is not copied in ahead of its stage.
            from .automation_harness import get_controlled_next_action

            get_controlled_next_action(job_id, workspace_root=workspace_root)
        return remap_evidence_ids(
            job_id,
            previous_job_id,
            write=write,
            workspace_root=workspace_root,
            previous_workspace_root=previous_workspace_root,
        )
    except Exception as e:
        return {"status": "failed", "error": str(e)}


def submit_revision_plan(job_id: str, workspace_root: str | None = None) -> dict:
    """Validate a revision_plan.json for revise_existing workflows.

    Pre-validates all changes against the base document, checks for
    conflicts and unresolvable changes, and returns a diff preview.
    Call this before publish_report for revision workflows.
    """
    import json

    try:
        run_dir = run_dir_for(job_id, workspace_root=workspace_root)

        # Load base_document_sections
        sections_path = run_dir / "base_document_sections.json"
        if not sections_path.exists():
            return {
                "status": "error",
                "message": (
                    "base_document_sections.json not found. "
                    "This tool is only for revise_existing workflows."
                ),
            }

        with open(sections_path, encoding="utf-8") as f:
            base_sections = json.load(f)

        # Load revision_plan
        plan_path = run_dir / "revision_plan.json"
        if not plan_path.exists():
            return {
                "status": "error",
                "message": (
                    "revision_plan.json not found. "
                    "Create it first (see 04_revision_plan.md brief)."
                ),
            }

        with open(plan_path, encoding="utf-8") as f:
            revision_plan = json.load(f)

        # Run diff validation
        from report_workflow.nodes.base_document_diff import (
            compute_revision_diff,
            write_diff_report,
        )

        diff_result = compute_revision_diff(base_sections, revision_plan)

        # Write report
        report_path = write_diff_report(job_id, diff_result)

        # Determine status
        has_errors = (
            len(diff_result["unresolvable"]) > 0
            or len(diff_result["conflicts"]) > 0
        )

        if has_errors:
            # The counts alone sent the author into diff_report_path to learn
            # which change failed and why; the harness passes `message` on as
            # the error, so the reasons belong in it.
            details = "; ".join(
                f"change {item['change_index']}: {item['reason']}"
                for item in diff_result["unresolvable"][:5]
            ) + "".join(
                f"; changes {a} and {b} overlap" for a, b in diff_result["conflicts"][:5]
            )
            return {
                "status": "validation_failed",
                "job_id": job_id,
                "message": (
                    f"Revision plan has issues: "
                    f"{len(diff_result['unresolvable'])} unresolvable change(s), "
                    f"{len(diff_result['conflicts'])} conflict(s). "
                    f"{details.lstrip('; ')}. "
                    f"Fix revision_plan.json and call again."
                ),
                "diff_report_path": report_path,
                "total_changes": diff_result["total_changes"],
                "valid_changes": diff_result["valid_changes"],
                "unresolvable": diff_result["unresolvable"],
                "conflicts": diff_result["conflicts"],
            }

        return {
            "status": "ok",
            "job_id": job_id,
            # This validates the plan, not the job. A revision still needs the
            # same claim matrix, outline, section drafts, and sentence map as a
            # new draft, and promising publication here sent authors into three
            # successive rejections that each revealed one more requirement.
            # The controlled router already knows what is outstanding; point at
            # it rather than restating a list that would drift.
            "message": (
                f"Revision plan validated: {diff_result['valid_changes']}/"
                f"{diff_result['total_changes']} changes are valid. "
                f"Call get_next_action to see what this job still "
                f"needs before publish_report."
            ),
            "diff_report_path": report_path,
            "preview": diff_result["preview"],
        }

    except Exception as e:
        return {"status": "failed", "error": str(e)}


def preview_revision_diff(job_id: str, workspace_root: str | None = None) -> dict:
    """Preview the diff that revision_plan.json would produce (read-only).

    Does NOT modify state or apply any changes. Use this to inspect
    what the revision would do before committing.
    """
    import json

    try:
        run_dir = run_dir_for(job_id, workspace_root=workspace_root)

        sections_path = run_dir / "base_document_sections.json"
        plan_path = run_dir / "revision_plan.json"

        if not sections_path.exists():
            return {"status": "error", "message": "base_document_sections.json not found."}
        if not plan_path.exists():
            return {"status": "error", "message": "revision_plan.json not found."}

        with open(sections_path, encoding="utf-8") as f:
            base_sections = json.load(f)
        with open(plan_path, encoding="utf-8") as f:
            revision_plan = json.load(f)

        from report_workflow.nodes.base_document_diff import compute_revision_diff

        diff_result = compute_revision_diff(base_sections, revision_plan)

        return {
            "status": "ok",
            "job_id": job_id,
            "total_changes": diff_result["total_changes"],
            "valid_changes": diff_result["valid_changes"],
            "unresolvable": diff_result["unresolvable"],
            "conflicts": diff_result["conflicts"],
            "preview": diff_result["preview"],
        }

    except Exception as e:
        return {"status": "failed", "error": str(e)}


def _mcp_named_aliases() -> None:
    """Documentation anchor for the aliases defined below.

    The briefs, the skill docs and the MCP server all name the same seven
    entry points, and for a while they named them three different ways: an
    agent following a message to the letter called a tool that did not exist.
    The MCP names are the published ones, so they are the names here too.
    The older Python names stay because the CLI and existing callers use them.
    """


def get_controlled_next_action(job_id: str, workspace_root: str | None = None) -> dict:
    """Return the next controlled authoring stage and its write scope.

    This is the preferred Skill-facing entry point after ``start_report``.
    It gives the agent a single current stage, task brief, read-first files,
    allowed write paths, and any repair context from the previous failed
    attempt.
    """
    try:
        return _get_controlled_next_action(job_id, workspace_root=workspace_root)
    except Exception as e:
        return {"status": "failed", "job_id": job_id, "error": str(e)}


def submit_controlled_action(job_id: str, workspace_root: str | None = None) -> dict:
    """Validate the current controlled stage, enforcing harness write scope."""
    validators = {
        "claim_matrix": submit_claim_matrix,
        "outline": submit_outline,
        "drafts": submit_drafts,
        "revision_plan": submit_revision_plan,
        "artifact_lint": lint_agent_artifacts,
        "publish": submit_and_publish_report,
    }
    try:
        return run_controlled_stage(job_id, validators, workspace_root=workspace_root)
    except Exception as e:
        return {"status": "failed", "job_id": job_id, "error": str(e)}


# The published names. See _mcp_named_aliases above.
check_environment = check_setup
start_report = start_report_task
get_next_action = get_controlled_next_action
submit_action = submit_controlled_action
publish_report = submit_and_publish_report
lint_artifacts = lint_agent_artifacts
audit_engineering_report = run_engineering_audit
