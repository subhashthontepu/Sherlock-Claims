#!/usr/bin/env python3
"""Build the canonical `claims` table inside your own star-schema DuckDB
(fact_claim + fact_claim_line). Other tables are not changed.

    python skills/claims-data/scripts/use_own_db.py data/database/claims.duckdb --dry-run
    python skills/claims-data/scripts/use_own_db.py data/database/claims.duckdb --sample 5000
"""
import sys
from pathlib import Path

# Make the sherlock_claims package importable when run from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from sherlock_claims.claims_data.use_own_db import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
