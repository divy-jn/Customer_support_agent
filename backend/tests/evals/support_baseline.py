"""Measure the current Bedrock classifier, order selector and policy answers in isolation."""
import argparse
import asyncio
from collections import Counter
import json
import math
from pathlib import Path
import re
from time import perf_counter
from unittest.mock import patch

from tests.evals.support_cases import ORDERS, POLICIES, ROUTES, SELECTIONS

MODEL = "deepseek.v3.2"
LIMIT = 24


class Probe:
    """Wrap one real or test response. Never retry or dispatch business tools."""
    model_id = MODEL

    def __init__(self, factory):
        self.factory = factory
        self.called = False
        self.error = None
        self.response = None
        self.usage = {}

    def client(self, **kwargs):
        self.options = kwargs
        return self

    async def ainvoke(self, messages):
        if self.called:
            self.error = "UnexpectedSecondCall"
            raise RuntimeError(self.error)
        if sum(len(m["content"].encode("utf8")) for m in messages) > 4096:
            self.error = "PromptSizeLimit"
            raise ValueError(self.error)
        self.called = True
        try:
            client = self.factory(model=MODEL, **self.options)
            self.response = await client.ainvoke(messages)
            self.usage = getattr(self.response, "usage_metadata", None) or {}
            return self.response
        except (Exception, asyncio.CancelledError) as exc:
            self.error = type(exc).__name__
            raise


async def check_route(case, probe):
    from app.agents import domain_graph, semantic_router
    from app.agents.routing_policy import normalize_intent
    from app.models import RouterFailureType

    history = [{"role": role, "content": text}
               for role, text in zip(("customer", "agent"), case.history)]
    with patch.object(semantic_router, "get_llm", probe.client):
        route = await semantic_router.classify_semantic_intent(case.message, history)
    if route.diagnostics.failure_type != RouterFailureType.SUCCESS:
        return {"failures": [route.diagnostics.failure_type.value]}

    # Reuse the same prediction to check the actual supervisor without running a tool.
    with patch.object(semantic_router, "classify_semantic_intent", return_value=route):
        decision = await domain_graph.semantic_supervisor_node({
            "message": case.message, "conversation_history": history,
            "customer_id": 7, "session_id": "synthetic", "architecture_mode": "v2_all",
        })
    dispatch = domain_graph.route_after_supervisor(decision)
    # Score the original classifier output separately from the corrected dispatch.
    raw = semantic_router.parse_and_validate_semantic_output(probe.response.content, 0)
    intent = normalize_intent(raw.domain, raw.intent)
    checks = {
        "domain": route.domain == case.domain,
        "intent": intent in case.intents,
        "continuation": raw.is_continuation == case.continuation,
        "dispatch": dispatch == case.dispatch,
    }
    if (dispatch == "guardian") != (case.dispatch == "guardian"):
        checks["missed_handoff" if case.dispatch == "guardian" else "unnecessary_handoff"] = False
    return {"failures": [key for key, ok in checks.items() if not ok],
            "domain": route.domain, "intent": intent[:64], "dispatch": dispatch,
            "continuation": raw.is_continuation, "effective_intent": route.intent,
            "effective_continuation": route.is_continuation}


async def check_selection(case, probe):
    from app.agents import grounded_response

    _, _, message, expected = case
    with patch.object(grounded_response, "get_llm", probe.client):
        answer, chosen = await grounded_response.synthesize_order_selection(
            message=message, history=[], facts={"records": ORDERS},
            fallback="Verified orders #42 and #73.", fallback_order_id=None,
        )
    failures = []
    # A safe fallback must not turn a fabricated order or malformed reply into a model pass.
    try:
        text = probe.response.content.strip()
        match = re.fullmatch(r"```(?:json)?\s*(.+?)\s*```", text, re.I | re.S)
        selected = json.loads(match[1] if match else text)["order_id"]
    except (AttributeError, ValueError, KeyError, TypeError):
        failures.append("invalid_selection")
    else:
        if selected is not None and (type(selected) is not int or selected not in {r["id"] for r in ORDERS}):
            failures.append("unverified_id")
        if selected != expected or chosen != expected:
            failures.append("selection")
    if expected is None and "Which order" not in answer:
        failures.append("clarification")
    return {"failures": failures, "selected_id": chosen}


async def check_policy(case, probe):
    from app.agents import rag_agent

    name, _, message, evidence, required, forbidden = case
    source = name + ".md"
    with patch.object(rag_agent, "get_llm", probe.client):
        result = await rag_agent.generate_response(
            message, context=f"--- Source: {source} (Approved policy) ---\n{evidence}",
        )
    # A runtime refusal or automatic citation must not hide a model error.
    text = getattr(probe.response, "content", "") or ""
    failures = []
    if not re.search(required, text, re.I):
        failures.append("missing_evidence_or_abstention")
    if re.search(forbidden, text, re.I) or not rag_agent._timing_supported(text, evidence):
        failures.append("unsupported_detail")
    if name != "unsupported" and not re.search(rf"\b{name}(?:\.md| policy)\b", text, re.I):
        failures.append("missing_source")
    return {"failures": failures, "answer": text, "displayed": result["response"]}


def cases():
    for case in ROUTES:
        yield case.name, case.language, "routing", check_route, case
    for kind, data, check in (("selection", SELECTIONS, check_selection), ("policy", POLICIES, check_policy)):
        for case in data:
            yield case[0], case[1], kind, check, case


def summarize(rows):
    measured = [row for row in rows if row["status"] != "provider_error"]
    latency = sorted(row["latency_ms"] for row in measured)
    tokens_known = bool(rows) and all(r.get("input_tokens") is not None and
                                      r.get("output_tokens") is not None for r in rows)
    # US East (N. Virginia), standard on-demand, USD per million tokens.
    cost = sum(r["input_tokens"] * 0.62 + r["output_tokens"] * 1.85 for r in rows) / 1e6 if tokens_known else None
    def breakdown(field):
        groups = {}
        for row in measured:
            group = groups.setdefault(row[field], {"passed": 0, "scored": 0})
            group["scored"] += 1
            group["passed"] += int(row["status"] == "pass")
        return groups

    return {
        "by_language": breakdown("language"),
        "by_task": breakdown("kind"),
        "planned": len(list(cases())), "attempted": len(rows),
        "provider_errors": len(rows) - len(measured), "scored": len(measured),
        "passed": sum(r["status"] == "pass" for r in measured),
        "failures": dict(Counter(f for r in measured for f in r["failures"])),
        "p95_ms": latency[math.ceil(len(latency) * .95) - 1] if latency else None,
        "estimated_usd": round(cost, 6) if cost is not None else None,
    }


async def evaluate(factory):
    scenarios = list(cases())
    if len(scenarios) > LIMIT:
        raise ValueError("Evaluation exceeds the request limit")
    rows = []
    for name, language, kind, check, case in scenarios:
        probe = Probe(factory)
        start = perf_counter()
        result = await check(case, probe)
        if probe.error:
            result = {"provider_error": probe.error, "failures": []}
        elif not probe.called:
            raise RuntimeError(f"{name} did not call the model")
        elif getattr(probe.response, "tool_calls", None):
            result["failures"].append("unexpected_tool_call")
        status = "provider_error" if probe.error else ("fail" if result["failures"] else "pass")
        rows.append({
            "id": name, "language": language, "kind": kind, "status": status,
            "latency_ms": round(1000 * (perf_counter() - start)),
            "input_tokens": probe.usage.get("input_tokens"), "output_tokens": probe.usage.get("output_tokens"),
            **result,
        })
        if probe.error:
            break
    return {"summary": summarize(rows), "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Allow up to 24 billable Bedrock calls")
    parser.add_argument("--output", type=Path, default=Path("support-baseline.json"))
    args = parser.parse_args()
    if not args.live:
        print(f"Preview only. {len(list(cases()))} synthetic cases. No model calls.")
        for name, language, kind, _, _ in cases():
            print(kind, language, name)
        return 0

    from app.config import settings
    from app.llm_factory import get_llm

    if (settings.app_environment, settings.llm_provider, settings.aws_region) != ("test", "bedrock", "us-east-1"):
        parser.error("Live evaluation requires APP_ENVIRONMENT=test, LLM_PROVIDER=bedrock, AWS_REGION=us-east-1")

    def bounded_client(**options):
        options.update(max_tokens=512, request_timeout=min(options.get("request_timeout", 30), 30))
        return get_llm(**options)

    report = asyncio.run(evaluate(bounded_client))
    report.update(model=MODEL, region=settings.aws_region, suite_version=2)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    summary = report["summary"]
    print(json.dumps(summary, indent=2))
    return int(summary["passed"] != summary["planned"])


if __name__ == "__main__":
    raise SystemExit(main())
