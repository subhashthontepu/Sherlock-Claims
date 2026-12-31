"""Cases table and provider flags: save -> flag -> hidden -> cleared by the next load."""

import json

import duckdb
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from conftest import _build_db
from sherlock_claims import config
from sherlock_claims.agent import graph as agent
from sherlock_claims.agent.planner import ScriptedPlanner
from sherlock_claims.claims_data import database
from sherlock_claims.claims_data.demo_data import make_demo_claims
from sherlock_claims.investigation import cases
from test_app import app, click, html  # noqa: F401  (app is a fixture)


def pkg(pid="P034", kind="provider"):
    return {"subject_type": kind, "subject_id": pid, "risk_level": "High", "summary": "s",
            "evidence": ["e1"], "rules_triggered": ["R01"], "action": "case_note"}


def reload_data():
    df = make_demo_claims(n_claims=3000, seed=3)
    for c in ("service_date", "submit_date", "adjudication_date"):
        df[c] = df[c].dt.strftime("%Y-%m-%d")
    _build_db(df, config.db_path())


def rows(table):
    return database.query(f"SELECT * FROM {table}", db_path=config.db_path()).to_dict("records")


def investigate(thread, text):
    g = agent.build_graph(llm=ScriptedPlanner(), checkpointer=InMemorySaver())
    return g, agent.ask(g, thread, text)


def test_approve_writes_table_and_flag_reject_does_not(app_env):
    cases.apply_decision(pkg("P012"), {"decision": "reject", "reason": "no"}, [])
    assert cases.load_cases() == ([], {})
    r = cases.apply_decision(pkg(), {"decision": "approve"}, [])
    assert "warning" not in r
    row, = rows("cases")
    assert (row["case_id"], row["provider_id"], row["rules"]) == (r["case_id"], "P034", "R01")
    assert cases.flagged_providers() == {"P034": r["case_id"]}


def test_claim_case_flags_the_claims_provider(app_env):
    claim, prov = database.query("SELECT claim_id, provider_id FROM claims LIMIT 1",
                                 db_path=config.db_path()).iloc[0]
    cases.apply_decision(pkg(claim, "claim"), {"decision": "approve"}, [])
    assert list(cases.flagged_providers()) == [prov]
    assert cases.existing_case(pkg(prov)) and cases.existing_case(pkg(claim, "claim"))


def test_reload_clears_flags_keeps_cases(app_env):
    cases.apply_decision(pkg(), {"decision": "approve"}, [])
    reload_data()
    assert rows("provider_flags") == [] and cases.flagged_providers() == {}
    assert len(cases.list_cases()) == 1


def test_failed_load_keeps_flags(app_env, monkeypatch):
    cases.apply_decision(pkg(), {"decision": "approve"}, [])
    monkeypatch.setattr(database, "LOAD_LOG_DDL", "not sql")
    with pytest.raises(duckdb.Error):
        reload_data()
    con = duckdb.connect(str(app_env / "demo.duckdb"), read_only=True)
    assert con.execute("SELECT count(*) FROM provider_flags").fetchone()[0] == 1
    con.close()


def old_file(case_id, pid, at):
    c = {"case_id": case_id, "status": "saved", "action": "case_note", "package": pkg(pid),
         "decision": {"decision": "approve", "decided_at": at, "case_id": case_id}, "tool_log": []}
    (cases._dir(None) / f"{case_id}.json").write_text(json.dumps(c))


def test_older_case_files_are_imported_and_flag_only_if_after_last_load(app_env):
    old_file("CASE-1", "P001", "2020-01-01T00:00:00+00:00")
    old_file("CASE-2", "P002", "2099-01-01T00:00:00+00:00")
    assert [c["case_id"] for c in cases.list_cases()] == ["CASE-1", "CASE-2"]
    assert len(rows("cases")) == 2
    assert cases.flagged_providers() == {"P002": "CASE-2"}


def test_locked_database_still_saves_and_flags(app_env, monkeypatch):
    real = cases._write
    def locked(*a, **k):
        raise duckdb.IOException("locked")
    monkeypatch.setattr(cases, "_write", locked)
    r = cases.apply_decision(pkg(), {"decision": "approve"}, [])
    assert "warning" in r and cases.flagged_providers() == {"P034": r["case_id"]}
    monkeypatch.setattr(cases, "_write", real)
    assert cases.flagged_providers() == {"P034": r["case_id"]} and len(rows("cases")) == 1


def test_save_waits_for_an_open_reader(app_env):
    import threading
    con = database.get_connection(config.db_path())
    threading.Timer(0.5, con.close).start()
    assert "warning" not in cases.apply_decision(pkg(), {"decision": "approve"}, [])


def test_agent_refuses_flagged_provider_and_picks_the_next_one(app_env):
    g, out = investigate("a", "Investigate the provider with the most flagged claims")
    first = out["pending_approval"]["package"]["subject_id"]
    agent.resume(g, "a", {"decision": "approve"})
    _, out = investigate("b", f"Investigate provider {first}")
    assert "Cases tab" in out["answer"] and out["tool_calls_used"] == 0
    assert out["guardrail_events"][0]["rule"] == "G-IN-6"
    _, out = investigate("c", "Investigate the provider with the most flagged claims")
    assert out["pending_approval"]["package"]["subject_id"] != first
    _, out = investigate("d", f"How many claims does provider {first} have?")  # questions still work
    assert out["tool_calls_used"] == 1


def test_second_gate_for_the_same_provider_cannot_save_twice(app_env):
    g1, _ = investigate("a", "Investigate provider P034")
    g2, _ = investigate("b", "Investigate provider P034")
    agent.resume(g1, "a", {"decision": "approve"})
    out = agent.resume(g2, "b", {"decision": "approve"})
    assert len(cases.list_cases()) == 1
    assert any(e["rule"] == "G-CASE-7" for e in out["guardrail_events"])


def test_ui_hides_flagged_provider_until_reload(app):  # noqa: F811
    at = app(tab="inv", planner="scripted")
    before = len(at.selectbox[0].options)
    at.selectbox[0].select("P034").run()
    click(at, "Start investigation")
    click(at, "Approve")
    assert len(at.selectbox[0].options) == before - 1
    assert not any(o.startswith("P034 ") for o in at.selectbox[0].options)
    assert "P034 already has a saved case" in html(at)
    at.button(key="view_case").click().run()
    assert not at.exception
    assert "Provider P034 is flagged" in html(at) and "Evidence" in html(at)
    click(at, "Dashboard")
    assert at.button(key="case_P034").label == "View case"
    assert "inv_P034" not in [b.key for b in at.button]

    reload_data()
    at.run()
    assert "inv_P034" in [b.key for b in at.button]
    click(at, "Cases (1)")
    assert "flag cleared" in html(at)
