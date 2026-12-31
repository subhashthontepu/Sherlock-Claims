# Sherlock-Claims

Local learning app: a LangGraph agent for healthcare claims analytics and rule-based
fraud **risk indicators** (never fraud determinations), with one analyst approval before
any case is saved. Synthetic or public data only.

## Status (2026-12-30)

- Phase 1 load and validate: `data_loader.py`, `database.py`.
- Phase 2 analytics: `analytics.py` with **`get_aging_analysis`** (fully built and tested),
  `get_claims_inventory`, `get_pending_claims`, `get_trends`, `profile_dataset`.
- Phase 4/5 first cut: `fraud_rules.py` (R01 duplicate, R02 repeated billing, R04 amount above
  peer; R03, R05, R06, R07 not built yet) and `fraud_scoring.py` (score, levels, explanations).
- Phase 3/6 agent: `agent/graph.py` (LangGraph, Groq) with 10 tools from `tools.py`, a 10-call step
  limit and one approval gate (`propose_case_action` -> interrupt -> `cases.py`), SQLite checkpoints.
- `chat.py`: terminal chat including approve / edit / reject.
- `app.py` + `ui/render.py` + `dashboard.py`: Streamlit app laid out like the "working prototype" page,
  with three tabs (2026-12-18):
  - **Dashboard**: KPIs (claims, billed, pending, flagged Medium+), pending claims by age,
    rule hits, providers ranked by flagged claims with an **Investigate** button per provider.
  - **Investigate**: pick a provider, **Start investigation**, watch the tool calls live, then
    approve / edit / reject at the gate. A chat box beside it takes free questions.
  - **Cases (N)**: saved cases and rejections, newest first.
  Run `python -m streamlit run app.py`. Tab, planner, provider and conversation are kept in the
  URL (`?tab=inv&planner=scripted&provider=P034&thread=...`), so a link reopens the same view.
- `planner.py`: **Scripted planner (no LLM)**, selectable on the Investigate tab and the default
  when `GROQ_API_KEY` is not set. It drives the same agent graph, tools, 10-call limit and approval
  gate, but picks the next tool by fixed rules, so every run is repeatable and needs no key:
  inventory -> fraud rules -> (no flags: stop) explain risk -> rule definitions -> propose case.
  Switch to "Groq LLM" to test the real model on the same screen.
- `agent/guardrails.py` (2026-12-30): deterministic guardrails on input, tool calls, case
  proposals and output, logged to `output/guardrails/events.jsonl`. See
  `skills/fraud-investigation/references/guardrails.txt`.
- Cases and provider flags (2026-12-30): an approved case is a row in the DuckDB `cases` table
  (audit copy in `output/cases/CASE-*.json`) and flags its provider in `provider_flags`. A
  flagged provider leaves the Investigate list, the Dashboard shows **View case** instead, and
  the agent will not investigate it again. A rejection flags nothing. Loading claims again
  (`load_claims.py` or `use_own_db.py`) clears all flags and keeps the cases.
- `evals.py`: `python -m sherlock_claims.evals aging` (aging accuracy vs pandas, no key needed) and
  `python -m sherlock_claims.evals golden` (agent on `evals/golden_dataset.csv`: tool, args, grounded numbers, wording).
  Reports go to `output/evals/`.
- Not built: `generate_report` (`reporting.py`), fraud precision/recall eval (needs Phase 4 injected data), MCP servers (tools are direct calls).

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest -q                                   # 84 tests, no Groq key needed

# try it on demo data (or load a SynPUF carrier file instead)
python skills/claims-data/scripts/make_demo_data.py          # data/synthetic/demo_claims.csv
python skills/claims-data/scripts/load_claims.py data/synthetic/demo_claims.csv
cp .env.example .env                        # add GROQ_API_KEY
python -m sherlock_claims.agent.chat         # terminal
python -m streamlit run app.py              # web UI at http://localhost:8501 (works without a key: scripted planner)
```

Questions to try: "How old are our pending claims by payer?", "How long do payers take to
adjudicate?", "Investigate the provider with the most flagged claims and queue it for review."

## Use your own star-schema DuckDB (`skills/claims-data/scripts/use_own_db.py`)

If your DuckDB has `fact_claim` + `fact_claim_line` (and optionally `fraud_injection_log`,
`stg_syn_claims`), build the app's `claims` table inside it. Your other tables are not changed;
a `claims` VIEW, if present, is replaced by a table. Rerun it after every rebuild of your fact tables.

```bash
cp ~/Downloads/claims.duckdb data/database/claims.duckdb
python skills/claims-data/scripts/use_own_db.py data/database/claims.duckdb --dry-run   # check only
python skills/claims-data/scripts/use_own_db.py data/database/claims.duckdb               # all claims
python skills/claims-data/scripts/use_own_db.py data/database/claims.duckdb --sample 5000 # or ~5k claims
python -m streamlit run app.py
```

Mapping and GUESSes (see `skills/claims-data/references/source_mappings.md`): line_number = order within the claim;
CLOSED -> paid, BILLED -> pending, no denials; allowed = billed, paid = allowed (0 if pending);
NULL payer -> UNKNOWN; submit/adjudication dates and extra recent pending synthesized like the
SynPUF loader (seed 42); injected claims get their source claim's lines, rescaled to their billed
amount; diagnosis_code = stg_syn_claims.DIAGNOSIS1. Procedure codes are Synthea SNOMED/LOINC/RxNorm,
not CPT/HCPCS, so the 5-character code warning is expected.

## Aging analysis (`get_aging_analysis`)

Buckets 0-30, 31-60, 61-90, 90+ days (90+ = more than 90). Counted per claim (lines rolled up;
a claim with any pending line is pending).

| basis | claims | age |
|---|---|---|
| `open` (default) | pending | `as_of` - submit_date; `as_of` defaults to the latest date in the data |
| `turnaround` | paid, denied | adjudication_date - submit_date |

Options: `as_of`, `payer_id`, `provider_id`, `group_by` (payer, provider, status, month,
quarter, member; top_n groups with a count per bucket), `top_n` oldest claims.
Returns bucket counts, billed amounts and shares, avg/median/max age, oldest claims, notes.
With SynPUF the dates and pending status are synthesized, so open aging stays mostly under
60 days and turnaround under 45 (see `skills/claims-data/references/claims_aging.txt`).

## Agent flow

```
START -> agent -(tool calls)-> tools -(propose_case_action)-> approval (interrupt) -> agent -> END
```

Resume a paused run with `agent.resume(graph, thread_id, decision)` where decision is
`{"decision": "approve"}`, `{"decision": "edit", "edits": {...}}` or
`{"decision": "reject", "reason": "..."}`. Approved cases go to the `cases` table and `output/cases/CASE-*.json`
with the tool-call log; every decision (rejects too) is appended to `output/cases/decisions.jsonl`.

Model: `GROQ_MODEL` in `.env`, default `llama-3.3-70b-versatile` (`openai/gpt-oss-120b` is the
alternative to try).

## Canonical claims schema (one row per claim line)

claim_id, line_number, member_id, provider_id, payer_id, service_date, submit_date,
adjudication_date, status (paid / denied / pending), procedure_code, diagnosis_code,
billed_amount, allowed_amount, paid_amount, source

`line_number` and `source` are additions to the schema in the use case doc.

## SynPUF carrier mapping (assumptions marked GUESS in the code)

| Canonical | From | Note |
|---|---|---|
| claim_id / line_number | CLM_ID / line slot 1..13 | empty slots dropped |
| member_id | DESYNPUF_ID | |
| provider_id | PRF_PHYSN_NPI_n, else TAX_NUM_n, else claim's first provider | GUESS fallback |
| service_date | CLM_FROM_DT | |
| procedure_code | HCPCS_CD_n | |
| diagnosis_code | LINE_ICD9_DGNS_CD_n, else ICD9_DGNS_CD_1 | ICD-9, not ICD-10 |
| allowed_amount | LINE_ALOWD_CHRG_AMT_n | |
| paid_amount | LINE_NCH_PMT_AMT_n | |
| status | LINE_PRCSG_IND_CD_n: A/R = paid, other = denied | GUESS on R |
| billed_amount | = allowed | **synthesized**, no submitted charge in source |
| payer_id | "MEDICARE" | **synthesized**, single payer |
| submit_date | service + 1..30 days | **synthesized**, seeded |
| adjudication_date | submit + 7..45 days | **synthesized**, seeded |
| pending | 30% of claims submitted in the last 60 days of data | **synthesized** |

### SynPUF inpatient and outpatient (`synpuf_inpatient`, `synpuf_outpatient`)

These files have one payment per claim and no line amounts, so each claim is one row.

| Canonical | From | Note |
|---|---|---|
| procedure_code | outpatient HCPCS_CD_1; inpatient `DRG-<CLM_DRG_CD>`; else `ICD9P-<ICD9_PRCDR_CD_1>` | other HCPCS codes dropped |
| provider_id | PRVDR_NUM, else AT_PHYSN_NPI | facility, not physician |
| paid_amount | CLM_PMT_AMT | |
| allowed_amount | paid + primary payer paid + deductible + coinsurance + blood deductible | GUESS |
| status | CLM_PMT_AMT > 0 = paid, else denied, then the same pending rule | GUESS |

Dates, payer and billed follow the carrier rules. Several files can be loaded at once
(`python skills/claims-data/scripts/load_claims.py data/raw/*.csv`); each file is detected on its own.

Dataset decided 2026-12-15: SynPUF. Synthea is not mapped.

## Layout (skills format, 2026-12-19)

The project follows the Agent Skills layout: each skill is a folder with a `SKILL.md`
(YAML front matter `name` + `description`, then instructions), `scripts/` (runnable
CLIs) and `references/` (docs loaded when needed). Claims data and fraud investigation
are separate skills; the Python logic lives in one importable package.

```
sherlock-claims/
├── CLAUDE.md                     project guide for Claude Code
├── README.md
├── app.py                        Streamlit entry point
├── pyproject.toml, requirements.txt, .env.example, .streamlit/
├── skills/
│   ├── claims-data/              load, validate, analyse claims
│   │   ├── SKILL.md
│   │   ├── scripts/              load_claims.py, use_own_db.py, make_demo_data.py, claims_report.py
│   │   └── references/           canonical_schema.md, source_mappings.md, claims_aging.txt
│   └── fraud-investigation/      risk indicators, investigation, approval gate, cases
│       ├── SKILL.md
│       ├── scripts/              risk_report.py, investigate_provider.py, list_cases.py
│       └── references/           fraud_detection_rules.txt, guardrails.txt
├── sherlock_claims/              the Python package the skills and app use
│   ├── config.py, evals.py
│   ├── claims_data/              data_loader, database, use_own_db, demo_data, analytics
│   ├── investigation/            fraud_rules, fraud_scoring, cases, retrieval, reporting
│   ├── agent/                    graph (LangGraph), guardrails, tools, planner, prompts, chat
│   └── ui/                       dashboard (numbers), render (HTML helpers)
├── evals/golden_dataset.csv
├── data/{raw,processed,synthetic,database}/
├── output/{daily,fraud_reports,cases,archive}/
├── docs/                         UI screenshots
└── tests/
```

Notes:
- `search_knowledge` searches every `skills/*/references/*.txt` (set `KNOWLEDGE_DIR` to
  use one folder instead). The old top-level `knowledge/` folder is gone.
- Skill scripts can run from any folder; they add the project root to `sys.path`.
- To let Claude Code pick the skills up automatically, link them in:
  `mkdir -p .claude && ln -s ../skills .claude/skills`.
- Module renames: `agent.py` -> `sherlock_claims/agent/graph.py`, `ui.py` ->
  `sherlock_claims/ui/render.py`; the others kept their names inside their subpackage.

Added beyond the use case doc: `config.py` (settings from `.env`), `demo_data.py` (small canonical demo
file with planted duplicates, repeats and overpriced lines), `tests/fake_llm.py` (scripted model
so agent tests run offline).
