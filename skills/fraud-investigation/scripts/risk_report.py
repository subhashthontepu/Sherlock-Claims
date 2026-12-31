#!/usr/bin/env python3
"""Rule-based fraud RISK INDICATORS as JSON (never fraud determinations).

    python skills/fraud-investigation/scripts/risk_report.py summary --top 10
    python skills/fraud-investigation/scripts/risk_report.py rules --rules R01 R02 --provider P034
    python skills/fraud-investigation/scripts/risk_report.py explain --provider P034
    python skills/fraud-investigation/scripts/risk_report.py explain --claim C000123

Uses CLAIMS_DB_PATH from .env (default data/database/claims.duckdb), or --db.
"""
import sys
from pathlib import Path

# Make the sherlock_claims package importable when run from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import argparse  # noqa: E402
import json  # noqa: E402

from sherlock_claims.investigation import fraud_scoring  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("report", choices=["summary", "rules", "explain"])
    ap.add_argument("--db", default=None, help="DuckDB file (default: CLAIMS_DB_PATH)")
    ap.add_argument("--provider", dest="provider_id")
    ap.add_argument("--claim", dest="claim_id")
    ap.add_argument("--rules", nargs="*", dest="rule_ids")
    ap.add_argument("--top", type=int, default=10)
    a = ap.parse_args(argv)
    if a.report == "summary":
        out = fraud_scoring.get_risk_summary(top_n=a.top, provider_id=a.provider_id, db_path=a.db)
    elif a.report == "rules":
        out = fraud_scoring.run_fraud_rules(rule_ids=a.rule_ids, provider_id=a.provider_id,
                                            claim_ids=[a.claim_id] if a.claim_id else None, db_path=a.db)
    else:
        if not (a.claim_id or a.provider_id):
            ap.error("explain needs --claim or --provider")
        out = fraud_scoring.explain_claim_risk(claim_id=a.claim_id, provider_id=a.provider_id, db_path=a.db)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
