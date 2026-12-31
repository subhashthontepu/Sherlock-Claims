---
name: fraud-investigation
description: Score Sherlock-Claims claims against rule-based fraud risk indicators, explain why a claim or provider is flagged, investigate a provider with the agent, and save a case only after analyst approval. Use for risk summaries, rule hits, provider investigations and reviewing saved cases.
---

# Fraud investigation

Rule-based fraud **risk indicators** on top of the loaded claims, and the
investigation workflow that ends in one human approval gate. Needs claims in DuckDB
first (see the `claims-data` skill).

Run all commands from the project root, inside the venv. The database is
`CLAIMS_DB_PATH` from `.env` (default `data/database/claims.duckdb`).

## Workflow

1. **Find where the risk is.**
   `python skills/fraud-investigation/scripts/risk_report.py summary --top 10`
   gives flagged claims by level (Low <25, Medium 25-49, High 50-74, Critical 75+) and
   the top claims.
2. **See which rules fired.**
   `python skills/fraud-investigation/scripts/risk_report.py rules --provider P034`
   (add `--rules R01 R02` to limit the rules).
3. **Explain the flags.**
   `python skills/fraud-investigation/scripts/risk_report.py explain --provider P034`
   or `--claim C000123`. Reasons cite the stored evidence only.
4. **Investigate and decide.**
   `python skills/fraud-investigation/scripts/investigate_provider.py P034`
   runs the agent (scripted planner by default, `--llm` for Groq). It stops at the
   approval gate with the proposed case; the analyst approves, edits or rejects.
5. **Review cases.**
   `python skills/fraud-investigation/scripts/list_cases.py`. Approved cases are rows in
   the DuckDB `cases` table, with an audit copy in `output/cases/CASE-*.json`; every decision, rejections included, is appended to
   `output/cases/decisions.jsonl`.

A saved case flags its provider in `provider_flags`: the provider leaves the Investigate
list and is not investigated again. Loading claims again empties `provider_flags` and
keeps `cases`.

## Rules

- Findings are risk indicators for human review. Never call a claim or provider
  fraud or fraudulent.
- Nothing is saved without the analyst's decision at the gate. Only the approval
  node writes cases.
- At most 10 tool calls per investigation.
- Every number in an answer must come from a tool result.

## Guardrails

The agent runs every request through deterministic guardrails
(`sherlock_claims/agent/guardrails.py`): input (prompt injection, data-change requests,
re-identification, fraud-verdict questions), tool calls (ID and date checks, row cap,
loop guard), case proposals (must cite fraud-rule results, known rules, real figures, no
fraud wording) and output (fraud wording rewritten, invented figures flagged, PII
masked). Hits are logged to `output/guardrails/events.jsonl`. Full list with rule IDs:
[references/guardrails.txt](references/guardrails.txt).

## Rule set

Built: R01 duplicate claim, R02 repeated billing, R04 amount above peer benchmark.
Not built yet: R03, R05, R06, R07 and provider score P01. Weights and thresholds are
untuned drafts. Full definitions, weights and overlap design:
[references/fraud_detection_rules.txt](references/fraud_detection_rules.txt) (also
searched by the agent's `search_knowledge` tool).

## Code

- `sherlock_claims/investigation/`: `fraud_rules.py`, `fraud_scoring.py`,
  `cases.py` (approval gate persistence), `retrieval.py` (search over every skill's
  `references/*.txt`), `reporting.py` (placeholder).
- `sherlock_claims/agent/`: LangGraph agent (`graph.py`), guardrails, tools, scripted
  planner, prompts, terminal chat.
