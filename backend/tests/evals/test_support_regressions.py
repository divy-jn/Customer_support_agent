"""Offline regressions. The 80 matrix inputs never enter the paid 24-case suite."""
import json
from unittest.mock import patch

import pytest

from app.agents import semantic_router, rag_agent
from app.agents.routing_policy import is_order_delivery_date_question
from tests.evals.test_support_baseline import scripted, route_reply
from tests.evals.support_cases import ROUTES, POLICIES
from tests.evals import support_baseline


async def classify(message, history, intent="delivery_issue", domain="order"):
    reply = dict(domain=domain, intent=intent, sentiment="neutral", urgency="medium",
                 confidence=0.95, entities={}, is_continuation=True)
    client = scripted(json.dumps(reply))
    with patch.object(semantic_router, "get_llm", client.client):
        return await semantic_router.classify_semantic_intent(message, history)


@pytest.mark.parametrize("prefix", ["Woh", "Mera order", "Ye parcel", "Order #42", "Aur"])
@pytest.mark.parametrize("question", [
    "kab deliver hoga?", "kab tak aayega", "deliver kab hoga?", "kab milega?",
    "kab pahuchega?", "kab tak deliver hoga?", "kab ayega!", "kab tak pahunchega?",
])
async def test_arrival_estimates(prefix, question):
    message = f"{prefix} {question}"
    history = [{"role": "agent", "content": "Order #42 has shipped."}]
    result = await classify(message, history)
    assert result.intent == "track_order" and result.is_continuation
    assert is_order_delivery_date_question(message)


@pytest.mark.parametrize("subject", ["Mera order", "Order #42", "Ye parcel", "Woh"])
@pytest.mark.parametrize("problem", [
    "missing hai", "late hai, kab deliver hoga?", "deliver nahi hua", "damaged hai",
    "galat jagah deliver hua", "cancel karo", "return karna hai", "refund kab milega?",
    "deliver kab hoga? Agent se baat karni hai", "address change karna hai",
])
async def test_never_convert_complaints_or_actions_to_tracking(subject, problem):
    message = f"{subject} {problem}"
    result = await classify(message, [])
    assert result.intent == "delivery_issue" and not result.is_continuation
    assert not is_order_delivery_date_question(message)


async def test_no_context_and_no_duplicate_current_message():
    msg = "Can you change this for me?"
    duplicate = [{"role": "customer", "content": msg}]
    reply = json.loads(route_reply(next(c for c in ROUTES if c.name == "unclear")))
    reply["is_continuation"] = True
    probe = scripted(json.dumps(reply))
    with patch.object(semantic_router, "get_llm", probe.client), patch.object(
        probe, "ainvoke", wraps=probe.ainvoke,
    ) as call:
        route = await semantic_router.classify_semantic_intent(msg, duplicate)
    assert not route.is_continuation
    assert call.await_args.args[0][-1]["content"].count(msg) == 1
    assert duplicate == [{"role": "customer", "content": msg}]


@pytest.mark.parametrize("answer", [
    "Return within **14 days** from the date of purchase.",
    "You have 14 days after delivery.",
    "You have 15 days.",
    "Return within 14 days from purchase. Source: returns.md",
])
async def test_timing_fabrication_is_blocked_and_scored(answer):
    result = await support_baseline.check_policy(POLICIES[0], scripted(answer))
    assert "unsupported_detail" in result["failures"]
    assert "couldn't verify" in result["displayed"]


async def test_grounded_window_with_start_and_single_source():
    probe = scripted("You have **14 days** after delivery.")
    with patch.object(rag_agent, "get_llm", probe.client):
        result = await rag_agent.generate_response("Time?",
            context="--- Source: returns.md (Approved policy) ---\nReturns within 14 days after delivery.")
    assert result["context_used"] and result["response"].endswith("Source: returns.md")
    assert not rag_agent._timing_supported("14 days after delivery", "14 days after purchase. 7 days after delivery.")


async def test_raw_scoring_survives_runtime_corrections():
    case = next(c for c in ROUTES if c.name == "followup_hi")
    raw = json.loads(route_reply(case))
    raw["intent"] = "delivery_issue"
    row = await support_baseline.check_route(case, scripted(json.dumps(raw)))
    assert row["failures"] == ["intent"]
    assert row["effective_intent"] == "track_order"
