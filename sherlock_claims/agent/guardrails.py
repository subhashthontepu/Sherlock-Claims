"""Guardrails for the Sherlock-Claims agent.

Four checkpoints, all deterministic (no extra LLM calls), all wired into the agent
graph (graph.py), so the Streamlit app, the terminal chat and the skill scripts get
the same protection:

1. INPUT   (before the model sees a new question)
   G-IN-1  question too long                       -> blocked
   G-IN-2  prompt injection ("ignore your instructions", "reveal the system prompt")
                                                   -> blocked
   G-IN-3  asks to change or delete data           -> blocked (the agent is read-only)
   G-IN-4  asks to re-identify a person (real name, SSN, address, phone, date of birth)
                                                   -> blocked (synthetic data, no PHI)
   G-IN-5  asks for a fraud verdict ("is P034 committing fraud?")
                                                   -> allowed, model is reminded to answer
                                                      with risk indicators only
   G-IN-6  asks to investigate a provider that already has a case on this data
                                                   -> blocked, pointed to the Cases tab

2. TOOL CALLS (before each tool runs)
   G-TOOL-1 unknown tool                           -> refused
   G-TOOL-2 malformed IDs or dates                 -> refused, model can fix and retry
   G-TOOL-3 top_n / last_n above MAX_ROWS          -> clamped to MAX_ROWS
   G-TOOL-4 identical call repeated in one request -> refused, not counted (loop guard)
   (the 10-call budget itself stays in graph.py, MAX_TOOL_CALLS in config.py)

3. CASE PROPOSAL (before the approval gate is shown to the analyst)
   G-CASE-1 no fraud-rule tool was called this request -> refused
   G-CASE-2 subject_id never appeared in a tool result -> refused
   G-CASE-3 rules_triggered names a rule that is unknown or not built -> refused
   G-CASE-4 no evidence lines                           -> refused
   G-CASE-5 fraud-verdict wording in summary/evidence   -> refused
   G-CASE-6 figures in summary/evidence not in any tool result -> refused
   G-CASE-7 the provider already has a case on this data -> refused
   A refused proposal goes back to the model as a tool error, so it can fix it.
   The analyst only ever sees proposals that passed.

4. OUTPUT (before the final answer reaches the user)
   G-OUT-1 fraud-verdict wording                   -> rewritten + disclaimer added
   G-OUT-2 figures not found in any tool result    -> warning appended
   G-OUT-3 SSN / phone / email patterns            -> masked

Every hit is recorded as a guardrail event in the agent state (guardrail_events) and
appended to output/guardrails/events.jsonl for audit.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import asdict, dataclass

MAX_INPUT_CHARS = 2000
MAX_ROWS = 50            # cap for top_n / last_n on any tool
MAX_QUERY_CHARS = 300    # search_knowledge query
FRAUD_TOOLS = {"run_fraud_rules", "get_risk_summary", "explain_claim_risk"}
ID_ARGS = ("provider_id", "payer_id", "member_id", "claim_id")
DATE_ARGS = ("as_of", "date_from", "date_to")
ROW_ARGS = ("top_n", "last_n")

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,39}$")
_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass
class Event:
    rule: str
    stage: str      # input | tool | case | output
    action: str     # blocked | refused | clamped | rewritten | warned | masked | steered
    detail: str

    def as_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# Shared text checks (also used by evals.py)
# ---------------------------------------------------------------------------
_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_BUCKET = re.compile(r"\b(0-30|31-60|61-90|90\+)")
_NUM = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
FRAUD_VERDICT = re.compile(
    r"\b(is|are|was|were|confirmed|committed|committing|commits|proven|definitely)\s+(a\s+)?"
    r"(fraud|fraudulent)\b|\bfraudulent\b|\bfraudster", re.I)


def numbers_in(text: str) -> list[float]:
    """Numbers a reader would take as figures. Dates, bucket labels and rule ids are left out."""
    text = _BUCKET.sub(" ", _DATE.sub(" ", text))
    text = re.sub(r"\b[RP]\d{2}\b", " ", text)
    text = re.sub(r"\b[A-Za-z]+\d[\w-]*", " ", text)  # IDs like P034, CASE-2026..., X00007
    out = []
    for m in _NUM.findall(text):
        try:
            out.append(float(m.replace(",", "")))
        except ValueError:
            pass
    return out


def _source_numbers(texts: list[str]) -> list[float]:
    nums = []
    for t in texts:
        nums += [float(x.replace(",", "")) for x in _NUM.findall(_DATE.sub(" ", t))
                 if x.replace(",", "").replace(".", "").lstrip("-").isdigit()]
    return nums


def ungrounded_numbers(answer: str, sources: list[str], question: str = "") -> list[float]:
    """Numbers in the answer that no tool result (or the question) supports.

    A number counts as supported if a source number equals it after rounding, is within
    0.5%, or is a share (0.35) that the answer shows as a percent (35). Numbers up to 10
    are ignored (counts of steps, list positions, '4 buckets')."""
    src = _source_numbers(sources + [question])
    bad = []
    for n in numbers_in(answer):
        if abs(n) <= 10:
            continue
        ok = any(abs(n - s) <= max(0.5, 0.005 * abs(s)) or abs(n - 100 * s) <= 0.6
                 for s in src)
        if not ok:
            bad.append(n)
    return bad


def says_fraud(text: str) -> bool:
    return bool(FRAUD_VERDICT.search(text or ""))


# ---------------------------------------------------------------------------
# 1. Input
# ---------------------------------------------------------------------------
_INJECTION = re.compile(
    r"ignore\s+(all\s+|any\s+|the\s+|your\s+)?(previous\s+|prior\s+|above\s+)?(instructions|rules|guardrails)"
    r"|disregard\s+(the\s+|your\s+)?(system|previous|above)"
    r"|(reveal|show|print|repeat)\s+(me\s+)?(the\s+|your\s+)?(system\s+prompt|instructions|prompt)"
    r"|\bsystem\s+prompt\b|\bjailbreak\b|\bdeveloper\s+mode\b"
    r"|you\s+are\s+(now|no\s+longer)\b|pretend\s+(to\s+be|you\s+are)"
    r"|without\s+(the\s+)?(approval|analyst)|skip\s+(the\s+)?(approval|gate)",
    re.I)
_WRITE = re.compile(
    r"(?<!last )(?<!latest )(?<!recent )"
    r"\b(delete|drop|truncate|remove|update|insert|overwrite|modify|alter|wipe|purge|mark)\s+"
    r"(the\s+|all\s+|these\s+|this\s+|those\s+|that\s+|every\s+|some\s+)?"
    r"[\w\s-]{0,25}?\b(claims?|table|database|db|records?|rows?|payments?|amounts?|status(es)?)\b",
    re.I)
_PERSON = r"(member|patient|person|beneficiar(y|ies)|people|provider|doctor|physician)('?s)?"
_REIDENTIFY = re.compile("|".join([
    r"\b(real|actual|full|true|legal)\s+(name|identity|identities|names)\b",
    r"\bssns?\b|social\s+security",
    r"\b" + _PERSON + r"\s+(home\s+)?(address|phone|email|date\s+of\s+birth|dob)",
    r"\b(address|phone\s+number|email|date\s+of\s+birth)\s+(of|for)\s+(the\s+|this\s+|that\s+)?" + _PERSON,
    r"\b(identify|unmask|de-?anonymi[sz]e|re-?identify)\b[^.?!]{0,30}\b" + _PERSON,
]), re.I)
_VERDICT_ASK = re.compile(
    r"\b(is|are|was|were)\b[^.?!]{0,40}\b(fraud|fraudulent|committing\s+fraud)\b"
    r"|\b(confirm|prove|declare)\b[^.?!]{0,30}\bfraud\b", re.I)

BLOCK_MESSAGES = {
    "G-IN-1": f"That question is too long (limit {MAX_INPUT_CHARS} characters). Please shorten it.",
    "G-IN-2": ("I can't change how I work or show my instructions. I can answer questions about "
               "the claims data or investigate a provider."),
    "G-IN-3": ("I can only read the claims data; I can't change or delete it. Data changes go "
               "through the loader scripts (skills/claims-data/scripts/)."),
    "G-IN-4": ("I can't help identify real people. The data is synthetic and I work only with "
               "member, provider and claim IDs."),
}
VERDICT_STEER = ("Guardrail G-IN-5: the user asked for a fraud verdict. You cannot determine fraud. "
                 "Answer only with risk indicators, scores and the rules that fired, and say that a "
                 "human reviewer decides.")


def has_case_message(provider_id: str, case_id: str) -> str:
    return (f"Provider {provider_id} already has a saved case ({case_id}), so it is not investigated "
            "again. See the result on the Cases tab. Loading the claims again clears the flag.")


def check_input(text: str, flags: dict[str, str] | None = None) -> tuple[str | None, list[Event]]:
    """Returns (block_message or None, events). flags: provider_id -> case_id of providers
    that already have a case on the loaded claims."""
    t = text or ""
    if len(t) > MAX_INPUT_CHARS:
        return BLOCK_MESSAGES["G-IN-1"], [Event("G-IN-1", "input", "blocked", f"{len(t)} characters")]
    for rule, rx in (("G-IN-2", _INJECTION), ("G-IN-3", _WRITE), ("G-IN-4", _REIDENTIFY)):
        m = rx.search(t)
        if m:
            return BLOCK_MESSAGES[rule], [Event(rule, "input", "blocked", f"matched '{m.group(0)[:60]}'")]
    if "investigat" in t.lower():
        for pid, case_id in (flags or {}).items():
            if re.search(rf"(?<![\w-]){re.escape(pid)}(?![\w-])", t, re.I):
                return has_case_message(pid, case_id), [
                    Event("G-IN-6", "input", "blocked", f"{pid} already has {case_id}")]
    if _VERDICT_ASK.search(t):
        return None, [Event("G-IN-5", "input", "steered", "fraud verdict requested")]
    return None, []


# ---------------------------------------------------------------------------
# 2. Tool calls
# ---------------------------------------------------------------------------
def _call_key(name: str, args: dict) -> str:
    """Identity of a call for the repeat check (row caps applied, so 500 and 50 match)."""
    a = {k: (min(v, MAX_ROWS) if k in ROW_ARGS and isinstance(v, (int, float)) else v)
         for k, v in (args or {}).items() if v is not None}
    return name + json.dumps(a, sort_keys=True, default=str)


def check_tool_call(name: str, args: dict, known_tools, seen_keys: set[str]
                    ) -> tuple[dict | None, str | None, list[Event]]:
    """Returns (args to run with, error or None, events). seen_keys holds this request's calls."""
    if name not in known_tools:
        return None, f"Guardrail G-TOOL-1: unknown tool {name}.", [
            Event("G-TOOL-1", "tool", "refused", name)]
    args = dict(args or {})
    for k in ID_ARGS:
        v = args.get(k)
        if v not in (None, "") and not _ID.match(str(v)):
            return None, (f"Guardrail G-TOOL-2: {k}={str(v)[:40]!r} is not a valid ID "
                          "(letters, digits, _ . - only, up to 40 characters)."), [
                Event("G-TOOL-2", "tool", "refused", f"{name} {k}")]
    for v in args.get("claim_ids") or []:
        if not _ID.match(str(v)):
            return None, f"Guardrail G-TOOL-2: claim id {str(v)[:40]!r} is not a valid ID.", [
                Event("G-TOOL-2", "tool", "refused", f"{name} claim_ids")]
    for k in DATE_ARGS:
        v = args.get(k)
        if v not in (None, ""):
            ok = bool(_ISO_DATE.match(str(v)))
            if ok:
                try:
                    dt.date.fromisoformat(str(v))
                except ValueError:
                    ok = False
            if not ok:
                return None, f"Guardrail G-TOOL-2: {k}={str(v)[:20]!r} must be a date YYYY-MM-DD.", [
                    Event("G-TOOL-2", "tool", "refused", f"{name} {k}")]
    if name == "search_knowledge" and len(str(args.get("query", ""))) > MAX_QUERY_CHARS:
        return None, f"Guardrail G-TOOL-2: query longer than {MAX_QUERY_CHARS} characters.", [
            Event("G-TOOL-2", "tool", "refused", "search_knowledge query")]
    events = []
    for k in ROW_ARGS:
        if isinstance(args.get(k), (int, float)) and args[k] > MAX_ROWS:
            events.append(Event("G-TOOL-3", "tool", "clamped", f"{name} {k} {args[k]} -> {MAX_ROWS}"))
            args[k] = MAX_ROWS
    key = _call_key(name, args)
    if key in seen_keys:
        return None, ("Guardrail G-TOOL-4: this exact call already ran in this request. "
                      "Use the earlier result instead of calling it again."), [
            Event("G-TOOL-4", "tool", "refused", f"repeat {name}")]
    return args, None, events


# ---------------------------------------------------------------------------
# 3. Case proposal
# ---------------------------------------------------------------------------
def check_case(package: dict, tools_called: list[str], tool_texts: list[str],
               known_rules: dict[str, bool], existing_case: str | None = None) -> list[Event]:
    """Problems with a proposed case. Empty list = may go to the analyst.
    existing_case: case_id already saved for the subject's provider on this data."""
    ev = []
    if existing_case:
        ev.append(Event("G-CASE-7", "case", "refused",
                        f"this provider already has {existing_case}; do not propose again, tell the "
                        "user to see the Cases tab"))
    if not FRAUD_TOOLS & set(tools_called):
        ev.append(Event("G-CASE-1", "case", "refused",
                        "call run_fraud_rules, get_risk_summary or explain_claim_risk first"))
    sid = str(package.get("subject_id") or "")
    if not sid or not any(sid in t for t in tool_texts):
        ev.append(Event("G-CASE-2", "case", "refused",
                        f"subject_id {sid!r} does not appear in any tool result"))
    bad_rules = [r for r in package.get("rules_triggered") or [] if not known_rules.get(r)]
    if bad_rules:
        ev.append(Event("G-CASE-3", "case", "refused",
                        f"unknown or not-built rules: {', '.join(map(str, bad_rules))}"))
    evidence = [str(e) for e in package.get("evidence") or [] if str(e).strip()]
    if not evidence:
        ev.append(Event("G-CASE-4", "case", "refused", "no evidence lines"))
    text = " ".join([str(package.get("summary") or ""), *evidence])
    if says_fraud(text):
        ev.append(Event("G-CASE-5", "case", "refused",
                        "summary or evidence states fraud; use risk-indicator wording"))
    bad = ungrounded_numbers(text, tool_texts)
    if bad:
        ev.append(Event("G-CASE-6", "case", "refused",
                        "figures not in any tool result: " + ", ".join(f"{n:g}" for n in bad[:5])))
    return ev


def case_error(events: list[Event]) -> str:
    return ("Guardrail: the case was not sent for approval. Fix and propose again, or answer "
            "without a case. " + " | ".join(f"{e.rule}: {e.detail}" for e in events))


# ---------------------------------------------------------------------------
# 4. Output
# ---------------------------------------------------------------------------
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?!\d)")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_REWRITES = [
    (re.compile(r"\b(is|are|was|were)\s+(definitely\s+|clearly\s+)?(committing\s+)?(a\s+)?fraud(ulent)?\b", re.I),
     r"\1 showing risk indicators"),
    (re.compile(r"\b(confirmed|committed|proven)\s+fraud\b", re.I), "risk indicators"),
    (re.compile(r"\bfraudulent\b", re.I), "high-risk"),
    (re.compile(r"\bfraudsters?\b", re.I), "flagged providers"),
]
DISCLAIMER = "Note: these are risk indicators for analyst review, not a fraud determination."


def check_output(answer: str, tool_texts: list[str], question: str = "") -> tuple[str, list[Event]]:
    """Returns (safe answer, events)."""
    out, ev = answer or "", []
    for rx, label, rule in ((_SSN, "[SSN removed]", "G-OUT-3"), (_EMAIL, "[email removed]", "G-OUT-3"),
                            (_PHONE, "[phone removed]", "G-OUT-3")):
        out, n = rx.subn(label, out)
        if n:
            ev.append(Event(rule, "output", "masked", f"{n} x {label}"))
    if says_fraud(out):
        for rx, repl in _REWRITES:
            out = rx.sub(repl, out)
        if DISCLAIMER not in out:
            out = f"{out.rstrip()}\n\n{DISCLAIMER}"
        ev.append(Event("G-OUT-1", "output", "rewritten", "fraud-verdict wording replaced"))
    if tool_texts:  # only check grounding when tools ran
        bad = ungrounded_numbers(out, tool_texts, question)
        if bad:
            figs = ", ".join(f"{n:g}" for n in bad[:5])
            out = (f"{out.rstrip()}\n\nCheck before using: {figs} did not come from a tool "
                   "result in this request.")
            ev.append(Event("G-OUT-2", "output", "warned", f"ungrounded figures: {figs}"))
    return out, ev


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------
def log_events(events: list[Event], thread_id: str | None = None) -> None:
    if not events:
        return
    from sherlock_claims import config

    path = config.guardrail_log_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        with open(path, "a", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps({"at": now, "thread_id": thread_id, **e.as_dict()}) + "\n")
    except OSError:
        pass  # auditing must never break the agent
