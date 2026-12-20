"""Offline probes for provider output and missing retrieval evidence."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.agents import rag_agent, semantic_router
from app.models import RouterFailureType

ROUTE = dict(domain="order", intent="track_order", sentiment="neutral",
             urgency="medium", confidence=0.9, is_continuation=False)


@pytest.mark.parametrize("bad", [
    None, [], {**ROUTE, "domain": []}, {**ROUTE, "intent": " "}, {**ROUTE, "intent": 42},
    {**ROUTE, "confidence": "0.3"}, {**ROUTE, "confidence": True},
    {**ROUTE, "confidence": float("nan")}, {**ROUTE, "confidence": -0.1},
    {**ROUTE, "confidence": 1.1}, {**ROUTE, "is_continuation": "false"},
    {**ROUTE, "entities": ["order_id"]},
])
def test_invalid_route_is_a_schema_failure(bad):
    result = semantic_router.parse_and_validate_semantic_output(json.dumps(bad), 17)
    assert result.diagnostics.failure_type == RouterFailureType.SCHEMA_VALIDATION_ERROR
    assert result.diagnostics.latency_ms == 17
    assert result.domain == "unknown"
    assert not result.is_continuation and not result.entities


@pytest.mark.parametrize("context", ["", "  ", "No relevant information found in the knowledge base."])
async def test_no_evidence_does_not_call_model(monkeypatch, context):
    factory = Mock()
    monkeypatch.setattr(rag_agent, "get_rag_llm", factory)
    result = await rag_agent.generate_response("How long is the warranty?", context=context)
    factory.assert_not_called()
    assert not result["context_used"] and not result["sources"]
    assert "couldn't verify" in result["response"]


@pytest.mark.parametrize("stage", ["retrieval", "initialization", "generation"])
async def test_unavailable_knowledge_does_not_leak_errors(monkeypatch, stage):
    error = RuntimeError("sensitive details")
    search = Mock(return_value="--- Source: returns.md (Relevance: 0.96) ---\nReturn within 7 days.")
    client = SimpleNamespace(ainvoke=AsyncMock(side_effect=error))
    factory = Mock(return_value=client)
    if stage == "retrieval":
        search.side_effect = error
    if stage == "initialization":
        factory.side_effect = error
    monkeypatch.setattr(rag_agent, "retrieve_as_context", search)
    monkeypatch.setattr(rag_agent, "get_rag_llm", factory)
    result = await rag_agent.generate_response("Can I return this?")
    assert result["response"] and result.get("error")
    assert "sensitive details" not in str(result)
    assert not result["context_used"] and not result["sources"]
    if stage == "retrieval":
        factory.assert_not_called()


async def test_retrieval_timeout_does_not_start_generation(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(rag_agent, "get_rag_llm", factory)
    monkeypatch.setattr(rag_agent, "RETRIEVAL_TIMEOUT_SECONDS", 0.02, raising=False)
    async def slow(*args, **kwargs):
        await asyncio.sleep(5)
    monkeypatch.setattr(rag_agent.asyncio, "to_thread", slow)
    result = await asyncio.wait_for(rag_agent.generate_response("What is the policy?"), 0.5)
    assert result["error"] == "TimeoutError"
    factory.assert_not_called()


@pytest.mark.parametrize("content", ["", "  ", None])
async def test_blank_model_reply_does_not_claim_evidence(monkeypatch, content):
    client = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=content)))
    monkeypatch.setattr(rag_agent, "get_rag_llm", lambda: client)
    result = await rag_agent.generate_response("Return window?", context="Returns within 14 days.")
    assert result["response"].strip() and result.get("error")
    assert not result["context_used"] and not result["sources"]


async def test_short_followup_uses_previous_answer_and_preserves_roles(monkeypatch):
    search = Mock(return_value="--- Source: shipping.md (Relevance: 0.94) ---\nExpress takes 2 days.")
    client = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content="2 days (shipping.md)")))
    monkeypatch.setattr(rag_agent, "get_rag_llm", lambda: client)
    monkeypatch.setattr(rag_agent, "retrieve_as_context", search)
    result = await rag_agent.generate_response("And express?", conversation_history=[
        {"role": "user", "content": "How long is delivery?"},
        {"role": "assistant", "content": "Standard takes 6 days."},
    ])
    search.assert_called_once_with("Standard takes 6 days. And express?", top_k=5)
    assert "Customer: How long is delivery?" in client.ainvoke.await_args.args[0][1]["content"]
    assert result["sources"] == ["shipping.md"]
