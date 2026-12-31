#!/usr/bin/env python3
"""Write a small synthetic canonical claims file with planted duplicates, repeats and
overpriced lines (data/synthetic/demo_claims.csv). Load it with load_claims.py.

    python skills/claims-data/scripts/make_demo_data.py
"""
import sys
from pathlib import Path

# Make the sherlock_claims package importable when run from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from sherlock_claims.claims_data.demo_data import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
