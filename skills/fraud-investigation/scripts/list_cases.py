#!/usr/bin/env python3
"""List saved cases (output/cases/CASE-*.json). Rejections are in output/cases/decisions.jsonl.

    python skills/fraud-investigation/scripts/list_cases.py
"""
import sys
from pathlib import Path

# Make the sherlock_claims package importable when run from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import json  # noqa: E402

from sherlock_claims.investigation import cases  # noqa: E402

if __name__ == "__main__":
    print(json.dumps(cases.list_cases(), indent=2, default=str))
