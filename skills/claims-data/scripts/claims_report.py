#!/usr/bin/env python3
"""Read-only claims analytics as JSON: profile, inventory, pending, aging, trends.

    python skills/claims-data/scripts/claims_report.py profile
    python skills/claims-data/scripts/claims_report.py aging --basis open --group-by payer
    python skills/claims-data/scripts/claims_report.py aging --basis turnaround --payer PAY_A
    python skills/claims-data/scripts/claims_report.py inventory --group-by status
    python skills/claims-data/scripts/claims_report.py pending --min-age-days 60
    python skills/claims-data/scripts/claims_report.py trends --metric billed_amount --period quarter

Uses CLAIMS_DB_PATH from .env (default data/database/claims.duckdb), or --db.
"""
import sys
from pathlib import Path

# Make the sherlock_claims package importable when run from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import argparse  # noqa: E402
import json  # noqa: E402

from sherlock_claims.claims_data import analytics  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("report", choices=["profile", "inventory", "pending", "aging", "trends"])
    ap.add_argument("--db", default=None, help="DuckDB file (default: CLAIMS_DB_PATH)")
    ap.add_argument("--payer", dest="payer_id")
    ap.add_argument("--provider", dest="provider_id")
    ap.add_argument("--group-by", dest="group_by")
    ap.add_argument("--basis", default="open", choices=["open", "turnaround"])
    ap.add_argument("--as-of", dest="as_of")
    ap.add_argument("--min-age-days", type=int, default=0)
    ap.add_argument("--metric", default="claims")
    ap.add_argument("--period", default="month")
    a = ap.parse_args(argv)
    scope = {"payer_id": a.payer_id, "provider_id": a.provider_id, "db_path": a.db}
    if a.report == "profile":
        out = analytics.profile_dataset(db_path=a.db)
    elif a.report == "inventory":
        out = analytics.get_claims_inventory(group_by=a.group_by, **scope)
    elif a.report == "pending":
        out = analytics.get_pending_claims(min_age_days=a.min_age_days, **scope)
    elif a.report == "aging":
        out = analytics.get_aging_analysis(basis=a.basis, as_of=a.as_of, group_by=a.group_by, **scope)
    else:
        out = analytics.get_trends(metric=a.metric, period=a.period, payer_id=a.payer_id, db_path=a.db)
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
