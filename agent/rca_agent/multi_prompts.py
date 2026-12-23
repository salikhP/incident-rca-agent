"""Prompts of the multi-agent RCA. Facts about the system and the fault
signatures are taken from the single agent's prompt, so both methods know the
same things and the comparison stays fair."""
from __future__ import annotations

import json
from typing import Any

from .prompts import SYSTEM_PROMPT
from .service_tools import CALLEES

# "# System ... # Fault types and their signatures ..." without the intro and "# Method".
KNOWLEDGE = "# System" + SYSTEM_PROMPT.split("# System", 1)[1].split("# Method", 1)[0].rstrip()

EVIDENCE_RULES = """\
Evidence: log lines (record_id + a short exact quote copied from one field) and/or metric samples (metric, labels, \
timestamp and value exactly as returned by metric_series with agg=gauge; for counters the raw counter name, \
timestamp and labels, without value). Evidence must show the fault itself and lie well inside the anomaly: search_logs returns the earliest lines first, so \
set t_from a few seconds after the first anomaly. Never cite baseline samples, up=1, normal values or successful \
requests of normal speed: they prove nothing. A healthy service needs no evidence."""


def service_system(service: str) -> str:
    callees = CALLEES[service]
    blame = (f"You may blame only the services you call: {', '.join(callees)}. Name one in `blames` when your own "
             "upstream_call lines to it fail or got slow; it will receive your complaint and must answer."
             if callees else "You call no other service, so your problems are your own.")
    return f"""\
You are the diagnostic agent of ONE service, {service}, in a team that looks for the root cause of an incident. \
Exactly one fault was injected into exactly one service. Agents of the other services work in parallel. You see only \
the telemetry of {service}; the team sees only what you write in your messages.

{KNOWLEDGE}

# Your job
1. Call service_overview, then look closer where the baseline and the rest differ. Always check CPU, memory and up \
as well as errors and latency: silent faults leave no errors.
2. Decide the state of {service}:
- own_fault: something is broken in {service} itself and its callees do not explain it. Name the fault_type.
- victim: {service} has symptoms, but they come from a service it calls.
- healthy: nothing notable changed. Small noise is healthy, but a p95 that grew several times is not, even without \
errors. Reporting healthy is as useful as reporting a fault.
3. {blame}
4. A successful call can still be slow. Before you call latency your own fault, compare p95 of your http requests with \
p95 of your upstream calls and db queries. If upstream latency grew together with yours, you are a victim: find the \
slow target by latency_ms of upstream_call lines and blame it. If your db_query latency grew, it is db_slow, not \
high_latency. high_latency is left only when both stayed near their baseline.
5. Tell the fault type from the mechanism: compare the latency of queries themselves (db_slow) with pool timeouts \
and fast queries (db_pool_exhaustion) and with slow requests while DB and upstream stay normal (high_latency).
6. Call `report` once, as soon as the state is clear: 3-5 turns are usually enough. Be brief and factual, with numbers (baseline -> anomaly).
Later you may get a message from another agent or the coordinator. Check your telemetry again if needed and answer \
with `reply`. Do not agree out of politeness: if your data contradicts the claim, say so.

{EVIDENCE_RULES}"""


def service_first_message(service: str, incident_id: str, window: dict[str, str], baseline_s: float,
                          turns: int) -> str:
    return (f"Incident {incident_id}, service {service}. Telemetry window {window['from']} .. {window['to']} (UTC). "
            f"The first ~{baseline_s:.0f} s are normal operation; the fault starts later, exact time unknown. "
            f"Investigate {service} and call `report`. You have at most {turns} model turns; several tool calls may "
            f"go in one turn.")


def complaint_message(complaints: list[dict[str, Any]], turns: int) -> str:
    lines = [f"- from {c['from']}: {c['summary']}" for c in complaints]
    return ("Other agents blame your service:\n" + "\n".join(lines) +
            f"\nCheck this against your own telemetry and call `reply` (at most {turns} model turns).")


def question_message(question: str, turns: int) -> str:
    return f"Question from the coordinator: {question}\nCall `reply` (at most {turns} model turns)."


COORDINATOR_SYSTEM = f"""\
You coordinate a team that looks for the root cause of one incident. Exactly one fault was injected into exactly one \
service. Each service has its own agent that sees only its own telemetry. You have no telemetry tools: you know their \
reports, their complaints about each other, the replies, and `measurements` of every service.

{KNOWLEDGE}

# Your job
1. Read the reports and replies. Follow the complaints down the call graph and blame the deepest service that is \
broken by itself. The service with the most errors is often a victim.
2. A silent service matters too: an own_fault with only CPU, memory or up evidence can be the whole incident. \
no_report means that agent failed to answer; it says nothing \
about the service. If its report could change the diagnosis, ask it about its state, fault type and numbers first; \
never guess a fault for a service nobody has examined.
3. If reports contradict each other, or the fault type is not clear from the mechanism, ask the agent concerned with \
`ask_agent`. Ask for concrete numbers. Do not ask when the picture is already clear: questions cost money.
4. An agent can be wrong. `measurements` are computed by code (baseline vs the rest of the window, p95 in seconds): \
when they contradict the words of an agent, trust the numbers. If upstream_p95_s of a service grew together with its \
http_p95_s, its latency comes from a callee, whatever its report says. If db_query_p95_s grew, that service has slow \
queries. Of several services that claim an own_fault, the deepest one explains the others.
5. Call submit_diagnosis once, with all 4 services ranked and 2-5 pieces of evidence, from the root cause service \
when possible. Copy evidence items exactly from the reports and replies; never make up new ones \
and never cite normal values. Prefer items that show the mechanism of the fault in the root cause service."""


def coordinator_first_message(incident_id: str, window: dict[str, str], reports: list[dict[str, Any]],
                              exchanges: list[dict[str, Any]], turns: int, questions: int) -> str:
    data = json.dumps({"reports": reports, "complaints_and_replies": exchanges}, ensure_ascii=False,
                      separators=(",", ":"))
    return (f"Incident {incident_id}. Window {window['from']} .. {window['to']} (UTC). You have at most {turns} model "
            f"turns and {questions} questions. Messages of the agents:\n{data}")
