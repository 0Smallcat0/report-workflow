# AGENTS.md

Authoritative repository guide for agents developing `report-workflow`. This is
the single source of truth for the repo's development contract: concepts, layout,
commands, stage lists, artifact contract, hard gates, and extension points.

- Operating the skill to generate a report → `skills/report-workflow/SKILL.md` and its
  `reference/` files.
- Human-facing overview and install → `README.md`.
- `CLAUDE.md` and `AGENT_ONBOARDING.md` are thin entry points that defer here.

## Concepts

`report-workflow` is a deterministic source-to-report pipeline for evidence-backed
DOCX reports. The Python package does not call an LLM. It owns parsing, evidence
normalization, artifact contracts, validation gates, DOCX rendering, checkpoints,
and published package assembly. The external agent owns judgment, claim
selection, outlining, and drafting.

Three phases:

1. **Prepare** — parse sources, normalize evidence, select/freeze a report
   profile, load a blueprint, and write agent task briefs.
2. **Author** — the agent writes `claim_matrix.json`, `outline.json`, drafts
   (`structured_drafts.json` or `section_drafts/*.md`), and `sentence_map.jsonl`.
3. **Validate + Render** — the pipeline validates artifacts, resolves citations,
   checks factuality and profile contracts, renders DOCX, and packages outputs
   with QA artifacts under `published/qa/`.

## Project Layout

The installed package lives under `src/report_workflow/`; `pyproject.toml` uses
`package-dir = {"" = "src"}`. Keep edits inside `src/report_workflow/` unless the
task explicitly targets docs, tests, packaging, or skill metadata.

Key files:

- `src/report_workflow/profiles.py`: profile registry, aliases, inference, and
  reference-template mode selection.
- `src/report_workflow/blueprints/*.yaml`: profile-specific section structures.
- `src/report_workflow/policies/policy_pack.py`: profile policy objects used by
  validation gates.
- `src/report_workflow/nodes/intake.py`: intake, profile selection, and frozen
  `report_profile.json` creation.
- `src/report_workflow/nodes/blueprint_plan.py`: blueprint loading from the
  selected profile.
- `src/report_workflow/run_workflow.py`: canonical prepare/validate/render node
  lists.
- `src/report_workflow/agent_wrapper.py`: agent-skill entry points.
- `src/report_workflow/mcp_server.py`: MCP server (`report-workflow-mcp`,
  optional `[mcp]` extra) exposing `verify_claims`, `list_report_profiles`,
  and `get_workflow_status`; see `docs/mcp.md`.

- `docs/check/`: the reference-checking web page. `web_check.py` runs
  `reference_list.py` and `reference_match.py` under Pyodide, so those two
  modules import only the standard library. `scripts/build_check_page.py`
  assembles the site; `.github/workflows/pages.yml` publishes it.

## Commands

```powershell
pip install -r requirements.txt
pip install -e .

python -m compileall -q src tests
python -m unittest discover -s tests -v

report-workflow prepare --prompt "..." --source path\to\src.txt --output out\dir --profile engineering_lab_report
report-workflow prepare --prompt "..." --source data.csv:source_data --source base.docx:base_document --output out\dir --profile engineering_lab_report --intent revise_existing
report-workflow validate --job-id <job_id> [--verbose] [--dry-run] [--deep-audit]
report-workflow render --job-id <job_id>
report-workflow status --job-id <job_id>
report-workflow run --job-id <job_id> [--verbose]
report-workflow diff --job-id <a> --against <b>
report-workflow export --job-id <id> [--checkpoint <name>] [--output <file>]
report-workflow diagnose --job-id <id> [--verbose]
report-workflow invalidate-cache --job-id <id> [--sources] [--drafts]
report-workflow check-references draft.docx [--no-search] [--json out.json]
report-workflow check-draft draft.docx --source a.pdf [--source b.pdf] [--appendix out.md] [--no-images] [--json out.json]
python scripts/run_draft_benchmark.py --check
```

`check-references` needs no job: it reads the reference list of a finished
`.docx`, `.md`, `.txt` or `.bib` and checks each entry against doi.org, arXiv,
Crossref and OpenAlex (`reference_match.py`). It exits `2` when any reference is
`mismatch`, `not_found` or `retracted`; `needs_review` does not fail it.
`check-draft` needs no job or network either: it looks up each figure and
quotation of a finished draft on the pages of the given sources
(`draft_check.py`) and exits `2` when any is not found.

`--source PATH:ROLE` may be repeated. Valid artifact roles are `source_data`
and `base_document`. The role suffix is parsed only when the trailing token is
one of those roles, so Windows paths such as `C:\path\to.txt` are safe. CLI
`prepare` requires the same explicit user preflight decision record as the
agent-skill entry point; a recorded `install`/`installed` choice does not
override a still-missing dependency.

CLI exit codes: `0` success, `1` crash, `2` hard-block failure, `3` waiting for
agent-authored artifacts.

## Public Contract

`report_profile` is the only public report-shape selector. Do not add or document
alternate public selectors, subtypes, or detail levels. Built-in profile IDs:

- `engineering_lab_report`
- `academic_paper`
- `business_report`
- `proposal`
- `admissions_report`
- `admissions_project_report`
- `custom`
- `quant_research_memo`

Profiles control blueprint selection, policy strictness, aliases, front matter,
abstract rules, citation behavior, figure/table contracts, tone rules, and
reference-template behavior. The workflow DAG should remain stable; nodes read
profile policy through `get_policy(...)`. Profile descriptions for operators live
in `skills/report-workflow/reference/profiles.md`.

## Scope

The pipeline is feature-complete for what it set out to do. Eight profiles, two
languages, a user-supplied `.docx` template, revision of an existing document,
the CLI, the agent skill, and the MCP gate surface are the whole product. Work
from here is defect repair, not expansion.

Settled, and not to be reopened without the owner saying so in the current
session:

- No ninth profile, and no second public selector for report shape. The
  eighth, `quant_research_memo`, was added on 2026-08-29 and kept by the owner
  on 2026-10-16; it runs in the end-to-end benchmark like the other seven. See
  "Public Contract" above: `report_family`, family flags, detail levels,
  subtypes, and variants are all gone and stay gone.
- No semantic layer in the checker. The gates are lexical so the verdict is
  reproducible; entailment is what an NLI model or an LLM judge is for, and this
  project is the deterministic pass in front of one.
- No second rendering backend. pandoc, with `python-docx` as the degraded
  fallback.
- No venue or journal formatting. `--reference-docx` delegates layout to the
  user's own template.
- No web UI, hosted service, or anything requiring an account.
- No inflating a benchmark by deleting cases. The documented misses in the
  adversarial corpus mark the measured edge of lexical checking; they are the
  credibility, not a backlog.
- No OCR. A PDF page with no text layer (a scanned slide, a table pasted as a
  picture) yields no evidence; its facts are written uncited, and its figures
  need the text supplied as a source of its own, since FU blocks an uncited one (37-23, review 2026-12-05).
- FE does not derive a bound, a range or an approximation from raw values: 「相差不到
  10⁻⁷」, 「桿長 20–160」 and 「幾十年」 are not checked against the figures they
  summarize. A derived figure is made citable with `register_derived_evidence`
  (min/max over a table, or a formula), and an approximate count is not read as
  a number at all (37-05, 37-23, review 2026-12-05).

A misleading message is a defect, not a cosmetic issue. Several releases exist
because the tool reported the wrong reason for stopping, and the wrong reason
costs a reader more than the stop does.

`CONTRIBUTING.md` states the same boundary for people arriving from outside.

## Stage Lists

`src/report_workflow/run_workflow.py` owns the canonical stage sequence. Each
stage contains deterministic substeps recorded in `job_events.jsonl` as
`STAGE/SUBSTEP`. Keep this section synchronized when changing stage lists.

Prepare:

```text
SPEC_PLAN -> SOURCE_INGEST -> EVIDENCE_BUILD -> FIGURE_RECOMMEND ->
NOTEBOOK_SYNC -> AGENT_TASKS
```

Validate:

```text
AGENT_ARTIFACTS -> PLAN_LOCK -> METADATA_GATE -> CONTENT_ASSEMBLY ->
DRAFT_GATES -> EVIDENCE_AND_CLAIMS -> FINAL_QA
```

Render:

```text
TEXT_POLISH -> DOCX_BUILD -> RENDER_QA -> REFERENCE_QA -> PUBLISH
```

`POST_RENDER_VALIDATE` writes `post_render_validate_report.json` and
`post_render_layout_manifest.json` (an audit artifact for rendered DOCX
structure: renderer used, file size, paragraph/table/figure counts, heading
summary, table previews, front-matter preview, related render QA reports, and
issues). `ARTIFACTS` packages QA files under `published/qa/`, including
`final_qa_summary.json`/`.md` (the delivery-level QA entry point combining QA
gate, factuality, artifact lint, engineering audit, chart visual-quality review,
and render-layout evidence),
`template_style_map.json`/`.md` (reference-DOCX mode, renderer, applied-reference
status, key styles, rendered style usage, template-fidelity warnings), and
`template_field_fill_report.json`/`.md` (which structured fields were rendered
into the final DOCX). These summaries do not add new hard gates.

## State and Persistence

`ReportState` is the source of truth. It carries `spec`, `plan`, `sources`,
`drafts`, `citations`, `qa`, `output`, `runtime`, `flags`, `knowledge_sync`, and
`research`. Each stage writes `checkpoint_<STAGE>.json` and
`checkpoint_latest.json` under `output/<slug>--<job_id>/`.

## Blueprints and Policies

`BLUEPRINT_PLAN` loads the YAML file declared by the frozen profile contract.
`section_order` is authoritative for required `outline.json` and
`section_drafts/*.md` coverage. Use profile policy instead of string-branching:

```python
from ..policies import get_policy

policy = get_policy(state.spec.get("report_profile", "academic_paper"))
```

## Agent Artifact Contract

Prepare writes task briefs under `output/<slug>--<job_id>/agent_tasks/`. The agent
writes into the run directory:

- `claim_matrix.json`
- `outline.json`
- `structured_drafts.json` as an optional low-drift input for new drafts
- `section_drafts/*.md`
- `sentence_map.jsonl`
- `revision_plan.json` for `task_intent=revise_existing`

Every evidence-backed sentence in section drafts must include
`[CITE:<evidence_id>]`, and those IDs must match `sentence_map.jsonl`. When
`structured_drafts.json` is supplied and canonical draft artifacts are missing,
`SECTION_DRAFT` compiles it into Markdown section drafts and `sentence_map.jsonl`.

`AGENT_ARTIFACTS` begins with `DERIVED_EVIDENCE`, which recomputes every
derivation registered in `derived_evidence.json` and refreshes the matching
`E_D_<id>` rows in `evidence_ledger.jsonl` before `CLAIM_PLAN` resolves any
citation. Registered values are recomputed rather than trusted; an `expect`
that disagrees with the rows hard-blocks and names both numbers.

`outline.json` also carries what the outline must account for. `OUTLINE_PLAN`
writes `derived_table_coverage.json` recording what happened to each:

- `unused_derived_evidence` — `{evidence_id: reason}`. Every cross tabulation in
  the ledger is placed (a claim cites it, or a figure draws on it) or waived
  here with a reason. A minimum reason length and a no-duplicate-reasons rule
  were tried and removed: they measured rule-following, and the delivered
  document was byte-identical with and without them.

A blueprint section marked `counter_evidence` carries at least two claims. A
section marked `must_answer_prompt_questions` has the task statement's questions
listed against it in the outline brief — extracted by
`report_workflow.prompt_questions.extract_questions` — and answers them in prose.
Neither is an id-mapping exercise any more; `undermines` and `answers` were both
bookkeeping the reader never saw.

Three recorded runs declined a block of work by making a false statement about
the tool or the data, and no gate reads a sentence like that:

- "the two tables share no common column", written to explain skipping the
  cross tabulation. Both key on `asin`; a blind judge did the analysis by hand
  from the same files and got 44 of 66 listings in the $200–800 band, and all
  three judges named its absence as the report's largest gap.
- a sales-figure ranking whose top three were a telescope and two memory cards,
  retired into the adversarial corpus as limitation `l5` — every figure real,
  the population wrong.
- `figure_recommendations.json` returned 10 recommendations — scatter 5,
  table 4, histogram 1 — and `figure_plan.json` recorded
  `generated_figure_count: 0`. The stated reason was that the recommendations
  "flag on every one of them" that the units differ and a shared Y axis would
  mislead. That warning is on the 4 `table` entries only; the other 6 recommend
  charts and carry no such note. A reason true of 4 of 10 declined 10 of 10.

The repair for all three is the same shape and is not a gate: compute the thing
and put it in front of the author where the decision is made. Joinable pairs
are listed in the brief; the recommendation summary states the distribution by
type beside the count. Whether an author who can see them writes differently is
not yet measured — that is what the next recorded run is for. A rule of the
form "N were offered and 0 were used, so name each refusal" is the shape this
repo has already removed twice for measuring rule-following.

Statistics over structured sources are evidence. `EVIDENCE_BUILD` writes
summary units for every table — row and per-column value counts, numeric
column quartiles, categorical group counts and shares — each carrying a
`derivation` block naming the file, the row filter, the columns, and the
operation. Anything else an author needs is registered through
`register_derived_evidence`. A ledger of one row per record can state what one
product costs and nothing about what the category costs, and an author who
discovers that mid-draft stops writing the figure rather than reporting a
block, so the loss never appears in any count.

Table cells are not citations. `cited_sources` reads narrative blocks only;
CSV/XLSX cells are read solely for columns named in `source_citation_columns`,
and image or CDN URLs are never references.

Read-only helpers: `query_evidence` for ledger lookup instead of loading huge
ledgers into context; `register_derived_evidence` to make a statistic over the
source rows citable; `lint_artifacts` to write `artifact_lint_report.json`
(artifact names, JSON paths, severity, messages, repair hints) before the full
validate/render path; `audit_engineering_report` (for `engineering_lab_report`) to
write `engineering_audit_report.json` with measurement extraction, unit-support
warnings, table-value support checks, and simple calculation checks.

When summarizing delivery readiness, inspect
`published/qa/final_qa_summary.json` first, then the figure-visual-quality,
template-style-map, and template-field-fill reports as the user's question
requires. `SCHOLARLY_QUALITY` used to write a review-grade report alongside
these; 672 lines produced an advisory nobody gated on plus one hard check, which
now lives in `PUBLICATION_NATURALNESS_PASS` where the same class of leak was
already blocked. Operator-facing
inspection order and the engineering publish checklist live in
`skills/report-workflow/reference/engineering-lab.md`.

## Revision Mode

For `task_intent=revise_existing`, `BASE_DOCUMENT_PARSE` extracts sections from the
single `base_document` source into `base_document_sections.json`.
`REVISION_APPLY` reads that file plus `revision_plan.json` and writes the merged
draft. `section_drafts/*.md` are not merged into the final document in this mode.

Do not edit `base_document_sections.json`, generated draft files, or checkpoint
JSON directly as an authoring shortcut. If disk artifacts are intentionally
changed during debugging, invalidate the affected checkpoint cache before
validating:

```powershell
report-workflow invalidate-cache --job-id <id> --sources --drafts
```

## Hard Gates

- Delivery mode is `fresh_doc`.
- Every publishable claim must cite existing evidence.
- Claim statuses `blocked`, `unverified`, and `disputed` are non-publishable.
- Claim type must be allowed by the cited evidence.
- Evidence-backed sentences must include matching `[CITE:<evidence_id>]`
  placeholders.
- Unresolved citation audit entries hard-fail.
- Placeholder prose, fake metadata, internal paths, and workflow artifacts must
  not leak into publication text.
- Claim content must appear in the evidence it cites. FE runs on the publish
  path, not only under `--deep-audit`; `factuality_report.json` records
  `checkers_run` and what "verified" means, and the delivery summary quotes
  both. A count reported without naming the checks behind it is a misleading
  message, which this repo treats as a defect.
- A single data row cannot ground a claim about the dataset. A digit that
  matches in an unrelated column is a coincidence; cite the derived statistic.
- Two rows cannot ground a trend. Where a claim quotes a pair of cells from a
  computed group table and its prose asserts a direction, FT reorders the whole
  table and recomputes: a column whose ordered group pairs *and* whose two ends
  both go the other way is blocked, with the real ordering printed. Same
  arithmetic as `expect`, over rows the tool already owns — not a semantic
  layer. It closes the gap a blind judge found: every figure in the sentence
  real and present in the cited evidence, and the relation drawn from them
  false.
- A band the prose names is a band the cited table has. A delivered report
  called a row labelled `1–2` 「1–3 星區間 49 則評論」 three times; the row and
  the 49 are right, 1–3 stars is 68 reviews, and FE — which compares numbers —
  found nothing. Three independent blind judges caught it and six checkers
  passed it. FL blocks only when the band appears in no cited table, by label
  or by the membership line they already print, *and* shares an endpoint with
  one that does: 「6–8 個工作天」 beside a price-band table is not a mislabel,
  and the author who gets both ends wrong is a miss this accepts.
- A relation asserted between *two* columns of a computed table is the relation
  those columns have. FT reads one column, which is structural: the pair of
  cells is what fixes which column and which direction. FT2 is the same
  arithmetic one dimension over, under the same two-part rule — ordered pairs
  and both ends must disagree — and additionally requires the claim to name
  both columns, because two columns is a larger coincidence space than one.
- A figure, an author-year citation or a quotation in the prose is one the
  sources hold, whether or not a claim covers it. FU reads the draft text, table
  captions and figure text; before it, five of six faults planted by an outside
  tester were delivered (4.42.0, 2026-12-23) because every other checker reads
  the claim matrix. It stays lexical: a wrong figure that the cited evidence
  states about something else passes, and small counts or rounded
  shares in words are not read.
- A cross tabulation the pipeline built is placed or waived by name with a
  reason. Leaving it unmentioned is the loss-by-omission this gate exists for:
  three runs of one task placed four of seven, then three, then two, and the
  document with two tables fewer failed nothing.
- A blueprint section marked `counter_evidence` carries at least two claims. A
  limitations section holding one is a disclaimer.
- `DOCX_RENDER` requires `qa_decision=pass`.

## Debugging Guidance

For factuality failures, inspect the fresh `factuality_report.json` from the run
directory. The factuality checker reads canonical disk artifacts (`claim_matrix.json`,
`evidence_ledger.jsonl`, `sentence_map.jsonl`); editing checkpoint snapshots does
not affect factuality checks. For artifact-shape failures, run
`lint_artifacts` first and inspect `artifact_lint_report.json`. For
engineering unit or calculation questions, inspect
`engineering_audit_report.json` before changing claim text or calculation prose.
For abstract failures, fix the authored abstract draft; common blockers are
trailing ellipses, incomplete final sentences, leftover `[CITE:]` or `[Source:]`
markers, placeholder text, and profile-specific word-count violations.

## Adding A Substep

1. Add `src/report_workflow/nodes/<name>.py` with `run_<name>(state:
   ReportState) -> ReportState`.
2. Import it in `src/report_workflow/run_workflow.py`.
3. Insert it as a `WorkflowStep` inside the appropriate `prepare_stages()`,
   `validate_stages()`, or `render_stages()` stage.
4. Raise `QAHardBlockError` for hard gates so remediation and failed checkpoints
   are written.
5. Update the Stage Lists section above if the canonical stage sequence changes.

## Git Hygiene

This repo may start dirty. Do not revert changes you did not make. Before
committing, verify that the diff boundary is clean and that unrelated dirty files
or generated output are not included.

## Verification

Before claiming a change is complete, run:

```powershell
python -m compileall -q src tests
python -m unittest discover -s tests -v
```

If a change touches profile behavior or skill docs, also run the documentation
contract tests:

```powershell
python -m unittest tests.test_roadmap_contracts.DocumentationContractTests -v
python scripts/render_skill_docs.py --check
```

If a change touches the factuality gates (`nodes/factuality_check.py`), also
re-verify the archived benchmark evidence (CI runs both):

```powershell
python scripts/run_report_benchmarks.py --check
python scripts/run_adversarial_benchmark.py --check
```

If gate behavior changed intentionally, regenerate the adversarial archive
(`python scripts/run_adversarial_benchmark.py`) and review the diff — corpus
expectations are assertions, so unexplained verdict drift is a regression.

A change that touches what reaches the deliverable — citation binding, source
tables, figure placement, the blueprints — also moves the report-quality
benchmark, which compares a live pipeline run against a recorded unassisted
write-up of the same source:

```powershell
python scripts/run_report_quality_benchmark.py --check
```

Two rules for that one. Do not edit
`benchmarks/fixtures/unassisted_baseline.md` to widen a gap — it is a recorded
artifact, and adjusting it is how a benchmark stops meaning anything. Do not
delete a dimension the harness loses; the archive records two losses on
purpose, and one of them is a fact about the metric rather than about the
pipeline.

The recorded arms carry a `Body SHA-256:` line in their own comment header,
taken over the file with every comment block removed, and `--check` recomputes
it. That catches an edit that was never followed by a re-record — the archived
scores describing a document that no longer exists. It does not settle the
conflict of interest in an author grading their own arm: anyone who wants the
number to move can edit the body and write the new hash in the same commit. The
tool arm carries one as well, rewritten by `scripts/record_tool_arm.py` on every
re-recording, and there it catches a fixture edited by hand instead of
re-recorded. What no hash can catch is a fixture the current code would no
longer produce: it matches a body nobody touched. Only re-recording shows that,
which is why CI re-records and diffs, and why `--check` passing is not evidence
that the tool arm is current.

The same comparison over raw data — three CSVs and a market question, against
the hand-built control that was ahead of the pipeline — is the drone-market
benchmark. It shares the other one's scorers by importing them, so a scorer
change cannot improve one arm and not the other:

```powershell
python scripts/run_drone_market_benchmark.py --check
```

The same two rules apply, and its archive records three losses. Its tool arm
places every table the pipeline built and registers none of its own, which is
what the `tables` loss measures: the gap to the control is what a real author
adds on top.
