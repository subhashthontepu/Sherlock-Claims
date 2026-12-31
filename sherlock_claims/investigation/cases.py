"""Case persistence behind the single approval gate (use case section 7).

Only the approval node of the agent calls these functions, and only after the
analyst decides. Approve / edit+approve -> the case is written to output/cases/ and
to the DuckDB `cases` table, and its provider is added to `provider_flags`. Reject ->
no case is saved and nothing is flagged; the decision and reason are recorded in
output/cases/decisions.jsonl (used later for reject rate per rule).

A flagged provider is left out of the investigation list; its result is on the Cases
tab. Loading claims again empties `provider_flags` (database.load_into_duckdb) and
keeps `cases`.

The JSON files are the audit copy. Files that are not in the table yet (saved before the
table existed, or while another program had the database locked) are added the next time
cases are read, and flag their provider only if they were decided after the last load.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path

import duckdb

from sherlock_claims import config
from sherlock_claims.claims_data import database

ACTIONS = ("case_note", "review_queue")
DECISIONS = ("approve", "edit", "reject")


def _dir(cases_dir) -> Path:
    d = Path(cases_dir) if cases_dir else config.cases_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def validate_decision(decision: dict) -> dict:
    if not isinstance(decision, dict) or decision.get("decision") not in DECISIONS:
        raise ValueError(f"decision must be a dict with decision in {DECISIONS}")
    if decision["decision"] == "reject" and not str(decision.get("reason") or "").strip():
        raise ValueError("A rejection needs a reason.")
    return decision


def apply_decision(package: dict, decision: dict, tool_log: list[dict],
                   cases_dir=None, db_path=None) -> dict:
    """Save or reject a proposed case. Returns what happened, for the agent."""
    decision = validate_decision(decision)
    d = _dir(cases_dir)
    kind = decision["decision"]
    final = dict(package)
    if kind == "edit":
        edits = {k: v for k, v in (decision.get("edits") or {}).items() if k in package}
        final.update(edits)
    record = {"decided_at": _now(), "decision": kind, "reason": decision.get("reason"),
              "analyst": decision.get("analyst"), "subject_type": package.get("subject_type"),
              "subject_id": package.get("subject_id"), "rules": package.get("rules_triggered", [])}

    if kind == "reject":
        record["case_id"] = None
        with open(d / "decisions.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
        return {"saved": False, "decision": "reject", "reason": decision["reason"]}

    case_id = f"CASE-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    record["case_id"] = case_id
    case = {"case_id": case_id, "status": "saved", "action": final.get("action"),
            "provider_id": _provider_of(final, db_path), "package": final, "proposed_package": package if kind == "edit" else None,
            "decision": record, "tool_log": tool_log,
            "disclaimer": "Risk indicators for analyst review, not a fraud determination."}
    path = d / f"{case_id}.json"
    path.write_text(json.dumps(case, indent=2, default=str), encoding="utf-8")
    with open(d / "decisions.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
    result = {"saved": True, "decision": kind, "case_id": case_id, "path": str(path),
              "provider_id": case["provider_id"]}
    try:
        _write(_db(db_path), [case], flag_all=True)
    except duckdb.Error as e:  # the file is safe; the next read adds it to the table
        result["warning"] = f"Saved to file, not yet to the cases table: {e}"
    return result


# ---------------------------------------------------------------------------
# `cases` and `provider_flags` tables
# ---------------------------------------------------------------------------
def _db(db_path) -> Path:
    return Path(db_path) if db_path else config.db_path()


def _utc(iso: str | None) -> datetime | None:
    """ISO text -> naive UTC, the way load_log stores times."""
    if not iso:
        return None
    t = datetime.fromisoformat(iso)
    return t.astimezone(timezone.utc).replace(tzinfo=None) if t.tzinfo else t


def _provider_of(package: dict, db_path=None) -> str | None:
    """The provider a case is about; for a claim case, the claim's provider."""
    sid = package.get("subject_id")
    if package.get("subject_type") != "claim":
        return sid
    db = _db(db_path)
    if not db.exists():
        return None
    try:
        df = database.query("SELECT provider_id FROM claims WHERE claim_id = ? LIMIT 1", [sid], db)
    except duckdb.Error:
        return None
    return None if df.empty else str(df.iloc[0, 0])


def _write(db: Path, new: list[dict], flag_all: bool = False) -> None:
    con = database.get_connection(db, read_only=False)
    try:
        con.execute("BEGIN")
        con.execute(database.CASES_DDL)
        con.execute(database.PROVIDER_FLAGS_DDL)
        con.execute(database.LOAD_LOG_DDL)
        loaded = con.execute("SELECT max(loaded_at) FROM load_log").fetchone()[0]
        for c in new:
            p, at = c["package"], _utc(c["decision"].get("decided_at"))
            con.execute("INSERT INTO cases VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                        [c["case_id"], at, c["decision"].get("decision"), p.get("action"),
                         p.get("subject_type"), p.get("subject_id"), c["provider_id"],
                         p.get("risk_level"), ", ".join(p.get("rules_triggered") or []),
                         p.get("summary"), json.dumps(c, default=str)])
            if c["provider_id"] and (flag_all or _after_load(at, loaded)):
                con.execute("INSERT INTO provider_flags VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                            [c["provider_id"], c["case_id"], at])
        con.execute("COMMIT")
    finally:
        con.close()  # an open transaction is rolled back


def _after_load(decided: datetime | None, loaded: datetime | None) -> bool:
    # decided_at has whole seconds, so compare whole seconds
    return decided is not None and (loaded is None or decided >= loaded.replace(microsecond=0))


def _read(db: Path) -> tuple[list[dict], dict[str, str], datetime | None]:
    """(cases in the table, flagged provider -> case_id, last load time)"""
    if not db.exists():
        return [], {}, None
    con = database.get_connection(db)
    try:
        have = {r[0] for r in con.execute("SELECT table_name FROM information_schema.tables "
                                          "WHERE table_schema = 'main'").fetchall()}
        saved = ([json.loads(r[0]) for r in con.execute(
            "SELECT case_json FROM cases ORDER BY case_id").fetchall()] if "cases" in have else [])
        flags = (dict(con.execute("SELECT provider_id, case_id FROM provider_flags").fetchall())
                 if "provider_flags" in have else {})
        loaded = (con.execute("SELECT max(loaded_at) FROM load_log").fetchone()[0]
                  if "load_log" in have else None)
        return saved, flags, loaded
    finally:
        con.close()


def load_cases(db_path=None, cases_dir=None) -> tuple[list[dict], dict[str, str]]:
    """(every saved case oldest first, flagged provider -> case_id).

    Case files missing from the table are added first. If the table can't be written
    (another program holds the database), they are still counted here."""
    db, d = _db(db_path), _dir(cases_dir)
    saved, flags, loaded = _read(db)
    known = {c["case_id"] for c in saved}
    new = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(d.glob("CASE-*.json"))
           if p.stem not in known]
    if not new:
        return saved, flags
    for c in new:
        if not c.get("provider_id"):
            c["provider_id"] = _provider_of(c["package"], db)
    if db.exists():
        try:
            _write(db, new)
            return _read(db)[:2]
        except duckdb.Error:
            pass
    for c in new:
        if c["provider_id"] and _after_load(_utc(c["decision"].get("decided_at")), loaded):
            flags.setdefault(c["provider_id"], c["case_id"])
    return sorted(saved + new, key=lambda c: c["case_id"]), flags


def list_cases(db_path=None) -> list[dict]:
    return load_cases(db_path)[0]


def flagged_providers(db_path=None) -> dict[str, str]:
    """Providers with a case on the claims loaded now: {provider_id: case_id}."""
    return load_cases(db_path)[1]


def existing_case(package: dict, db_path=None) -> str | None:
    """case_id already saved for this proposal's provider on the loaded claims, if any."""
    flags = flagged_providers(db_path)
    return flags.get(_provider_of(package, db_path)) if flags else None
