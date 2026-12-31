# Canonical claims schema

One row per claim line, in the DuckDB table `claims`. Every loader maps to this, so the
analytics and fraud rules never see source-specific columns.

| Column | Type | Note |
|---|---|---|
| claim_id | VARCHAR | |
| line_number | INTEGER | addition to the use case doc schema |
| member_id | VARCHAR | |
| provider_id | VARCHAR | |
| payer_id | VARCHAR | |
| service_date | DATE | |
| submit_date | DATE | |
| adjudication_date | DATE | NULL while pending |
| status | VARCHAR | `paid`, `denied` or `pending` |
| procedure_code | VARCHAR | |
| diagnosis_code | VARCHAR | |
| billed_amount | DECIMAL(12,2) | |
| allowed_amount | DECIMAL(12,2) | |
| paid_amount | DECIMAL(12,2) | |
| source | VARCHAR | addition: which loader produced the row |

Claim-level roll-up (used by every query, `CLAIMS_CTE` in `analytics.py`): a claim is
pending if any line is pending, denied if every line is denied, otherwise paid.
Provider and payer come from the lowest line number.

A `load_log` table records each load (source, rows, synthesized fields, validation).
