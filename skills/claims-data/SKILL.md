---
name: claims-data
description: Load, validate and analyse healthcare claims in the Sherlock-Claims DuckDB. Use for loading SynPUF or canonical files, building the claims table from a star-schema DuckDB, and read-only claims analytics such as inventory, pending claims, aging buckets, trends and dataset profiles.
---

# Claims data

Everything about the claims themselves: getting them into DuckDB in one canonical
schema, and answering operational questions about them. No fraud logic lives here
(see the `fraud-investigation` skill).

Run all commands from the project root, inside the venv. The database is
`CLAIMS_DB_PATH` from `.env` (default `data/database/claims.duckdb`); every script
also takes `--db`.

## 1. Get claims into DuckDB

Pick one source:

| Source | Command |
|---|---|
| Demo data (planted duplicates, repeats, overpriced lines) | `python skills/claims-data/scripts/make_demo_data.py` then `python skills/claims-data/scripts/load_claims.py data/synthetic/demo_claims.csv` |
| SynPUF carrier / inpatient / outpatient CSVs | `python skills/claims-data/scripts/load_claims.py data/raw/*.csv` (each file is detected on its own) |
| Your own star-schema DuckDB (`fact_claim` + `fact_claim_line`) | `python skills/claims-data/scripts/use_own_db.py data/database/claims.duckdb --dry-run`, then without `--dry-run` (add `--sample 5000` for a quick test set) |

`load_claims.py` validates before writing and refuses to load on errors unless
`--force` is given. Read the printed validation summary before going on.

## 2. Analyse claims (read-only)

`scripts/claims_report.py` prints JSON. Claim lines are rolled up to one row per claim.

```bash
python skills/claims-data/scripts/claims_report.py profile
python skills/claims-data/scripts/claims_report.py inventory --group-by status
python skills/claims-data/scripts/claims_report.py pending --min-age-days 60
python skills/claims-data/scripts/claims_report.py aging --basis open --group-by payer
python skills/claims-data/scripts/claims_report.py aging --basis turnaround --payer PAY_A
python skills/claims-data/scripts/claims_report.py trends --metric billed_amount --period quarter
```

Aging buckets are 0-30, 31-60, 61-90 and 90+ days. `open` ages pending claims from
submit date to the as-of date (default: latest date in the data); `turnaround` ages
paid and denied claims from submit to adjudication. Details in
[references/claims_aging.txt](references/claims_aging.txt).

## Rules

- Analytics are read-only. Only the load scripts write to DuckDB.
- Return aggregates or top-N rows, never whole tables.
- Say which fields are synthesized (SynPUF dates, payer, billed, pending status)
  when a number depends on them.

## Code and references

- Python: `sherlock_claims/claims_data/` (`data_loader.py`, `database.py`,
  `use_own_db.py`, `demo_data.py`, `analytics.py`).
- [references/canonical_schema.md](references/canonical_schema.md): the one schema every tool uses.
- [references/source_mappings.md](references/source_mappings.md): SynPUF and own-DB mappings, with GUESSes.
- [references/claims_aging.txt](references/claims_aging.txt): aging definitions (also searched by the agent's `search_knowledge` tool).
