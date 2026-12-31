#!/usr/bin/env python3
"""Investigate one provider with the agent and stop at the approval gate.

The agent runs its read-only tools (at most 10 calls), and if the risk indicators
justify it, proposes a case. Nothing is saved until the analyst approves, edits or
rejects at the prompt. Default planner is scripted (no LLM, repeatable); --llm uses Groq.

    python skills/fraud-investigation/scripts/investigate_provider.py P034
    python skills/fraud-investigation/scripts/investigate_provider.py P034 --llm
"""
import sys
from pathlib import Path

# Make the sherlock_claims package importable when run from anywhere.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

import argparse  # noqa: E402
import uuid  # noqa: E402

from sherlock_claims.agent import graph as agent  # noqa: E402
from sherlock_claims.agent.chat import _review  # noqa: E402
from sherlock_claims.agent.planner import ScriptedPlanner  # noqa: E402

QUESTION = "Investigate provider {pid} and propose a case only if the risk indicators justify one."


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Investigate a provider (approval gate included)")
    ap.add_argument("provider_id")
    ap.add_argument("--llm", action="store_true", help="use the Groq model instead of the scripted planner")
    a = ap.parse_args(argv)
    graph = agent.build_graph(llm=None if a.llm else ScriptedPlanner())
    thread = uuid.uuid4().hex[:8]
    out = agent.ask(graph, thread, QUESTION.format(pid=a.provider_id))
    while out["pending_approval"]:
        out = agent.resume(graph, thread, _review(out["pending_approval"]))
    if out["case_result"]:
        print(f"[case] {out['case_result']}")
    if out["answer"]:
        print(f"\nagent> {out['answer']}  ({out['tool_calls_used']} tool calls, thread {thread})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
