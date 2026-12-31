# Source mappings

Assumptions marked GUESS are also marked in the code and still need a decision.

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

## Own star-schema DuckDB (`use_own_db.py`)

Mapping and GUESSes (see the docstring in sherlock_claims/claims_data/use_own_db.py): line_number = order within the claim;
CLOSED -> paid, BILLED -> pending, no denials; allowed = billed, paid = allowed (0 if pending);
NULL payer -> UNKNOWN; submit/adjudication dates and extra recent pending synthesized like the
SynPUF loader (seed 42); injected claims get their source claim's lines, rescaled to their billed
amount; diagnosis_code = stg_syn_claims.DIAGNOSIS1. Procedure codes are Synthea SNOMED/LOINC/RxNorm,
not CPT/HCPCS, so the 5-character code warning is expected.
