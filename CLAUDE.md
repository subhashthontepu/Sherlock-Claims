# Sherlock-Claims

Local learning app: LangGraph agent (Groq, DuckDB, Streamlit) for healthcare claims
analytics and rule-based fraud RISK INDICATORS, with one analyst approval before any
case is saved. Synthetic or public data only.

## Skills

Work is split into two skills, each with a `SKILL.md`, `scripts/` and `references/`:

- `skills/claims-data/`: loading, validating and analysing claims (aging, inventory,
  pending, trends). Read its SKILL.md before touching data loading or analytics.
- `skills/fraud-investigation/`: fraud rules, risk scores, provider investigations,
  the approval gate and cases. Read its SKILL.md before touching rules or cases.

Skill scripts are thin CLIs over the `sherlock_claims` package. Put logic in the
package, not in the scripts.

## Conventions

- Never call anything fraud or fraudulent; say risk indicator.
- Analytics and tools are read-only; only loaders and the approval node write.
- DuckDB `cases` holds approved cases; `provider_flags` holds providers hidden from the
  Investigate list. Every load empties `provider_flags` and keeps `cases`.
- Guardrails live in `sherlock_claims/agent/guardrails.py`; add a test in
  `tests/test_guardrails.py` and a line in `skills/fraud-investigation/references/guardrails.txt`
  for every new rule.
- Run from the project root: `pytest -q`, `python -m streamlit run app.py`.
- Text files in `skills/*/references/*.txt` are what the agent's `search_knowledge`
  tool searches.
