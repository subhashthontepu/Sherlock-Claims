#!/usr/bin/env python3
"""Load claims files (SynPUF carrier/inpatient/outpatient or canonical CSV/Parquet),
map them to the canonical schema, validate, and write the DuckDB `claims` table.

    python skills/claims-data/scripts/load_claims.py data/raw/*.csv
    python skills/claims-data/scripts/load_claims.py data/synthetic/demo_claims.csv --source canonical
"""
import sys
from pathlib import Path

# Make the sherlock_claims package importable when run from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from sherlock_claims.claims_data.data_loader import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
