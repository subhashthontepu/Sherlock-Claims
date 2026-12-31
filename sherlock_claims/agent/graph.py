"""LangGraph agent for Sherlock-Claims.

Graph:

    START -> agent --(tool calls)--> tools --(propose_case_action?)--> approval -> agent
               |                       \\------------------------------------------> agent
               \\--(no tool calls)--> END

- agent    : the LLM (Groq by default) with the tools bound.
- tools    : runs read-only tools, counts calls, enforces MAX_TOOL_CALLS.
- approval : the single human gate. Builds the case package, calls
             langgraph interrupt(), and after the analyst's decision saves the
             case or records the rejection (cases.py).

State is checkpointed (SQLite by default), so a pending approval survives a
restart. Resume with Command(resume={"decision": "approve" | "edit" | "reject", ...}).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Annotated, Any, TypedDict

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt

from sherlock_claims.investigation import cases
from sherlock_claims.investigation.fraud_rules import RULES
from sherlock_claims import config
from sherlock_claims import config as _cfg  # node functions take a `config` argument
from sherlock_claims.agent import guardrails
from sherlock_claims.agent.prompts import LIMIT_REACHED, SYSTEM_PROMPT
from sherlock_claims.agent.tools import ALL_TOOLS, PROPOSE_TOOL, READ_ONLY_TOOLS


class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    tool_calls_used: int
    case_result: dict | None
    guardrail_events: list[dict]  # this request's guardrail hits (guardrails.py)


def get_llm() -> BaseChatModel:
    """Groq chat model from .env (GROQ_API_KEY, GROQ_MODEL)."""
    import os

    from langchain_groq import ChatGroq

    if not os.getenv("GROQ_API_KEY"):
        raise RuntimeError("GROQ_API_KEY is not set. Copy .env.example to .env and add your key.")
    return ChatGroq(model=config.groq_model(), temperature=0)


def _last_ai(state: AgentState) -> AIMessage | None:
    for m in reversed(state.get("messages", [])):
        if isinstance(m, AIMessage):
            return m
    return None


def _answered_ids(state: AgentState) -> set[str]:
    return {m.tool_call_id for m in state.get("messages", []) if isinstance(m, ToolMessage)}


def _turn(state: AgentState) -> list:
    """Messages of the current request: from the last user message on."""
    msgs = state.get("messages", [])
    for i in range(len(msgs) - 1, -1, -1):
        if isinstance(msgs[i], HumanMessage):
            return msgs[i:]
    return msgs


def _turn_tool_texts(state: AgentState) -> list[str]:
    return [str(m.content) for m in _turn(state) if isinstance(m, ToolMessage)
            and not str(m.content).startswith('{"error"')]


def _turn_calls(state: AgentState) -> list[dict]:
    """Tool calls already answered this request (name + args)."""
    done = _answered_ids(state)
    return [tc for m in _turn(state) if isinstance(m, AIMessage)
            for tc in m.tool_calls if tc["id"] in done]


def _record(state: AgentState, events: list, config_: dict | None = None) -> list[dict]:
    if not events:
        return state.get("guardrail_events") or []
    tid = ((config_ or {}).get("configurable") or {}).get("thread_id")
    guardrails.log_events(events, tid)
    return [*(state.get("guardrail_events") or []), *(e.as_dict() for e in events)]


def tool_log(state: AgentState) -> list[dict]:
    """Audit trail: every tool call with its arguments and (truncated) result."""
    results = {m.tool_call_id: m.content for m in state.get("messages", [])
               if isinstance(m, ToolMessage)}
    log = []
    for m in state.get("messages", []):
        if isinstance(m, AIMessage):
            for tc in m.tool_calls:
                log.append({"tool": tc["name"], "args": tc["args"],
                            "result": str(results.get(tc["id"], ""))[:4000]})
    return log


def build_graph(llm: BaseChatModel | None = None, checkpointer: Any = None):
    """Compile the agent graph. Pass a fake llm and an InMemorySaver in tests."""
    llm = llm or get_llm()
    llm_with_tools = llm.bind_tools(ALL_TOOLS)

    known_rules = {rid: r.implemented for rid, r in RULES.items()}

    def agent_node(state: AgentState, config: RunnableConfig) -> dict:
        msgs = [SystemMessage(SYSTEM_PROMPT), *state["messages"]]
        events = []
        last = state["messages"][-1] if state.get("messages") else None
        question = next((str(m.content) for m in reversed(state["messages"])
                         if isinstance(m, HumanMessage)), "")
        if isinstance(last, HumanMessage):  # a new request: input guardrails
            block, events = guardrails.check_input(str(last.content),
                                                    cases.flagged_providers())
            if block:
                return {"messages": [AIMessage(content=block)],
                        "guardrail_events": _record(state, events, config)}
        if any(e["rule"] == "G-IN-5" for e in (state.get("guardrail_events") or [])) or \
                any(e.rule == "G-IN-5" for e in events):
            msgs.append(SystemMessage(guardrails.VERDICT_STEER))
        if state.get("tool_calls_used", 0) >= _cfg.MAX_TOOL_CALLS:
            reply = llm.invoke(msgs + [SystemMessage(LIMIT_REACHED)])
            if isinstance(reply, AIMessage) and reply.tool_calls:  # model ignored the limit
                reply = AIMessage(content=reply.content or LIMIT_REACHED)
        else:
            reply = llm_with_tools.invoke(msgs)
        if isinstance(reply, AIMessage) and not reply.tool_calls:  # final answer: output guardrails
            text = reply.content if isinstance(reply.content, str) else str(reply.content)
            safe, out_ev = guardrails.check_output(text, _turn_tool_texts(state), question)
            events += out_ev
            if safe != text:
                reply = AIMessage(content=safe, id=reply.id)
        return {"messages": [reply], "guardrail_events": _record(state, events, config)}

    def tools_node(state: AgentState, config: RunnableConfig) -> dict:
        ai = _last_ai(state)
        used = state.get("tool_calls_used", 0)
        seen = {guardrails._call_key(tc["name"], tc["args"]) for tc in _turn_calls(state)}
        out, events = [], []
        for tc in ai.tool_calls:
            if tc["name"] == PROPOSE_TOOL:
                continue  # handled by the approval node
            if used >= _cfg.MAX_TOOL_CALLS:
                content = json.dumps({"error": LIMIT_REACHED})
            else:
                args, err, ev = guardrails.check_tool_call(tc["name"], tc["args"], READ_ONLY_TOOLS, seen)
                events += ev
                if err:
                    content = json.dumps({"error": err})
                else:
                    used += 1
                    seen.add(guardrails._call_key(tc["name"], args))
                    try:
                        content = READ_ONLY_TOOLS[tc["name"]].invoke(args)
                    except Exception as e:  # e.g. argument validation; let the model retry
                        content = json.dumps({"error": f"{type(e).__name__}: {e}"})
            out.append(ToolMessage(content=content, tool_call_id=tc["id"], name=tc["name"]))
        return {"messages": out, "tool_calls_used": used,
                "guardrail_events": _record(state, events, config)}

    def approval_node(state: AgentState, config: RunnableConfig) -> dict:
        ai = _last_ai(state)
        done = _answered_ids(state)
        calls = [tc for tc in ai.tool_calls if tc["name"] == PROPOSE_TOOL and tc["id"] not in done]
        out, result, events = [], state.get("case_result"), []
        for i, tc in enumerate(calls):
            if i > 0 or state.get("case_result"):
                out.append(ToolMessage(json.dumps({"error": "Only one case can be proposed per run."}),
                                       tool_call_id=tc["id"], name=PROPOSE_TOOL))
                continue
            # Case guardrails: a proposal that fails never reaches the analyst; the model
            # gets the reasons as a tool error and can fix it. Safe to re-run on resume.
            problems = guardrails.check_case(tc["args"], [c["name"] for c in _turn_calls(state)],
                                             _turn_tool_texts(state), known_rules,
                                             cases.existing_case(tc["args"]))
            if problems:
                events += problems
                out.append(ToolMessage(json.dumps({"error": guardrails.case_error(problems)}),
                                       tool_call_id=tc["id"], name=PROPOSE_TOOL))
                continue
            package = {**tc["args"], "tool_calls_used": state.get("tool_calls_used", 0)}
            # The run stops here and waits for the analyst. On resume, interrupt()
            # returns the decision. Code above this line runs again on resume, so
            # it must stay side-effect free.
            decision = interrupt({"type": "case_approval", "package": package})
            try:
                result = cases.apply_decision(package, decision, tool_log(state))
            except ValueError as e:
                result = {"saved": False, "error": str(e)}
            out.append(ToolMessage(json.dumps(result), tool_call_id=tc["id"], name=PROPOSE_TOOL))
        return {"messages": out, "case_result": result,
                "tool_calls_used": state.get("tool_calls_used", 0) + len(calls),
                "guardrail_events": _record(state, events, config)}

    def after_agent(state: AgentState) -> str:
        ai = _last_ai(state)
        return "tools" if ai is not None and ai.tool_calls else END

    def after_tools(state: AgentState) -> str:
        ai = _last_ai(state)
        return "approval" if any(tc["name"] == PROPOSE_TOOL for tc in ai.tool_calls) else "agent"

    g = StateGraph(AgentState)
    g.add_node("agent", agent_node)
    g.add_node("tools", tools_node)
    g.add_node("approval", approval_node)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", after_agent, {"tools": "tools", END: END})
    g.add_conditional_edges("tools", after_tools, {"approval": "approval", "agent": "agent"})
    g.add_edge("approval", "agent")
    return g.compile(checkpointer=checkpointer if checkpointer is not None else sqlite_checkpointer())


def sqlite_checkpointer():
    from langgraph.checkpoint.sqlite import SqliteSaver

    path = config.checkpoint_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSaver(sqlite3.connect(str(path), check_same_thread=False))


# ---------------------------------------------------------------------------
# Small driver API, shared by chat.py and (later) the Streamlit app.
# ---------------------------------------------------------------------------
def _outcome(graph, thread_id: str) -> dict:
    cfg = {"configurable": {"thread_id": thread_id}}
    snap = graph.get_state(cfg)
    pending = [i.value for i in snap.interrupts] if snap.interrupts else []
    msgs = snap.values.get("messages", [])
    answer = ""
    if not pending and msgs and isinstance(msgs[-1], AIMessage):
        answer = msgs[-1].content if isinstance(msgs[-1].content, str) else str(msgs[-1].content)
    return {"thread_id": thread_id, "answer": answer,
            "pending_approval": pending[0] if pending else None,
            "case_result": snap.values.get("case_result"),
            "tool_calls_used": snap.values.get("tool_calls_used", 0),
            "guardrail_events": snap.values.get("guardrail_events") or []}


def ask(graph, thread_id: str, text: str) -> dict:
    """Send one user message. A new request in a thread gets a fresh tool budget."""
    cfg = {"configurable": {"thread_id": thread_id}, "recursion_limit": 50}
    graph.invoke({"messages": [("user", text)], "tool_calls_used": 0, "case_result": None,
                  "guardrail_events": []}, cfg)
    return _outcome(graph, thread_id)


def resume(graph, thread_id: str, decision: dict) -> dict:
    """Resume a run paused at the approval gate with the analyst's decision.

    decision examples:
        {"decision": "approve"}
        {"decision": "edit", "edits": {"summary": "...", "action": "review_queue"}}
        {"decision": "reject", "reason": "Known resubmission after denial"}
    """
    from langgraph.types import Command

    cases.validate_decision(decision)
    cfg = {"configurable": {"thread_id": thread_id}, "recursion_limit": 50}
    graph.invoke(Command(resume=decision), cfg)
    return _outcome(graph, thread_id)
