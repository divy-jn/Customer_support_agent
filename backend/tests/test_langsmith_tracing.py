import asyncio
import json
import os
from functools import partial
from unittest.mock import AsyncMock, Mock, patch

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langsmith import Client, tracing_context
from langsmith.run_helpers import trace

from app import _configure_tracing_environment
from app.agents import db_agent
from app.llm_factory import _ObservedBedrockConverse


def test_dotenv_bootstrap_respects_process_aliases(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LANGSMITH_TRACING=true\nLANGCHAIN_PROJECT=from-file\nSUPABASE_KEY=ignored\n",
        encoding="utf-8",
    )
    for key in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING", "LANGSMITH_PROJECT", "LANGCHAIN_PROJECT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LANGCHAIN_PROJECT", "from-process")
    monkeypatch.delenv("SUPABASE_KEY", raising=False)
    try:
        _configure_tracing_environment(env_file)
        assert os.environ["LANGSMITH_TRACING"] == "true"
        assert os.environ["LANGCHAIN_PROJECT"] == "from-process"
        assert "LANGSMITH_PROJECT" not in os.environ
        assert "SUPABASE_KEY" not in os.environ
    finally:
        os.environ.pop("LANGSMITH_TRACING", None)


@pytest.mark.parametrize(
    ("process_environment", "file_environment", "expected_hidden"),
    [
        (None, None, "true"),
        (None, "development", "false"),
        ("test", "production", "false"),
        ("staging", "development", "true"),
        (" Production ", "development", "true"),
    ],
)
def test_trace_payload_defaults(
    tmp_path, monkeypatch, process_environment, file_environment, expected_hidden
):
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"APP_ENVIRONMENT={file_environment}\n" if file_environment else "",
        encoding="utf-8",
    )
    for key in (
        "APP_ENVIRONMENT",
        "LANGSMITH_HIDE_INPUTS",
        "LANGSMITH_HIDE_OUTPUTS",
        "LANGCHAIN_HIDE_INPUTS",
        "LANGCHAIN_HIDE_OUTPUTS",
    ):
        monkeypatch.delenv(key, raising=False)
    if process_environment:
        monkeypatch.setenv("APP_ENVIRONMENT", process_environment)

    modes = _configure_tracing_environment(env_file)

    assert os.environ["LANGSMITH_HIDE_INPUTS"] == expected_hidden
    assert os.environ["LANGSMITH_HIDE_OUTPUTS"] == expected_hidden
    expected_mode = "redacted" if expected_hidden == "true" else "full"
    assert modes == {"inputs": expected_mode, "outputs": expected_mode}


def test_trace_payload_flags_override_defaults(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LANGSMITH_HIDE_INPUTS=true\nLANGSMITH_HIDE_OUTPUTS=true\n", encoding="utf-8"
    )
    monkeypatch.setenv("APP_ENVIRONMENT", "production")
    monkeypatch.delenv("LANGSMITH_HIDE_INPUTS", raising=False)
    monkeypatch.delenv("LANGSMITH_HIDE_OUTPUTS", raising=False)
    monkeypatch.delenv("LANGCHAIN_HIDE_OUTPUTS", raising=False)
    monkeypatch.setenv("LANGCHAIN_HIDE_INPUTS", "false")

    modes = _configure_tracing_environment(env_file)

    assert modes == {"inputs": "full", "outputs": "hidden"}
    assert "LANGSMITH_HIDE_INPUTS" not in os.environ
    assert os.environ["LANGCHAIN_HIDE_INPUTS"] == "false"
    assert os.environ["LANGSMITH_HIDE_OUTPUTS"] == "true"


def test_chat_filter_limits_sensitive_text_and_ignores_unrelated_prompts():
    from app.chat_tracing import _chat_input, _chat_output

    preview = _chat_input({
        "message": "Order status? OTP is 123456 https://example.org/private?signature=abc",
        "pending_approval": {"token": "private"},
    })
    assert preview == {"message": "Order status? [REDACTED] [REDACTED]"}
    assert _chat_input({"messages": [[{"kwargs": {"content": "private records"}}]]}) == {}
    assert _chat_output({"generations": [[{"text": "private records"}]]}) == {}


async def test_hosted_chat_sends_filtered_graph_and_classifier_runs(monkeypatch):
    from app import chat_tracing
    from app.agents import domain_graph, general_agent, semantic_router
    from app.config import settings

    monkeypatch.setattr(settings, "agent_architecture_mode", "v2_all")
    monkeypatch.setenv("BUILD_GIT_SHA", "test-build")
    monkeypatch.setattr(chat_tracing, "CHAT_TRACE_MODES", {
        "inputs": "redacted", "outputs": "redacted",
    })
    monkeypatch.setattr(chat_tracing, "Client", partial(
        Client, api_url="http://127.0.0.1:9", auto_batch_tracing=False,
    ))
    classifier = _ObservedBedrockConverse.model_construct(
        model_id="deepseek.v3.2", region_name="us-east-1",
    )
    classification = json.dumps({
        "domain": "general", "intent": "faq", "sentiment": "neutral",
        "urgency": "medium", "confidence": 0.98, "is_continuation": False,
        "entities": {"name": "private entity"},
    })
    answer = AIMessage(
        content=classification,
        usage_metadata={"input_tokens": 600, "output_tokens": 107, "total_tokens": 707},
    )
    response = ChatResult(generations=[ChatGeneration(message=answer)])
    monkeypatch.setattr("langchain_aws.ChatBedrockConverse._generate", Mock(return_value=response))
    monkeypatch.setattr(semantic_router, "get_semantic_router_llm", lambda: classifier)
    monkeypatch.setattr(domain_graph, "find_customer_support_cases",
                        Mock(return_value='{"recent_count": 0, "cases": []}'))
    monkeypatch.setattr(general_agent.rag_agent, "generate_response", AsyncMock(return_value={
        "response": "Contact team@example.org for returns.", "sources": [], "context_used": True,
    }))
    state = {
        "session_id": "private-session", "customer_id": 101, "customer_name": "private name",
        "message": "Return policy for user@example.org?",
        "conversation_history": [{"role": "customer", "content": "private history"}],
    }

    chat_tracing._chat_client.cache_clear()
    try:
        with patch.object(Client, "request_with_retries") as send:
            with tracing_context(enabled=True), chat_tracing.chat_tracing():
                result = await domain_graph.domain_support_graph.ainvoke(state)
    finally:
        chat_tracing._chat_client.cache_clear()
    assert "team@example.org" in result["response"]
    runs = [
        json.loads(call.kwargs["request_kwargs"]["data"])
        for call in send.call_args_list if call.args[0] in {"POST", "PATCH"}
    ]
    root = next(run for run in runs if run.get("name") == "LangGraph" and run.get("outputs"))
    assert root["inputs"] == {"message": "Return policy for [REDACTED]?"}
    assert "Contact [REDACTED]" in root["outputs"]["response"]
    assert root["extra"]["metadata"]["git_sha"] == "test-build"
    model = next(run for run in runs if run.get("name") == "_ObservedBedrockConverse" and run.get("outputs"))
    assert model["inputs"] == root["inputs"]
    assert model["outputs"] == {"intent": "faq"}
    assert model["extra"]["metadata"]["usage_metadata"]["total_tokens"] == 707
    for run in runs:
        payload = json.dumps([run.get("inputs"), run.get("outputs")])
        assert "private" not in payload
        assert "@example.org" not in payload


async def test_bedrock_and_legacy_planner_trace_under_one_turn(monkeypatch):
    bedrock = _ObservedBedrockConverse.model_construct(model_id="deepseek.v3.2", region_name="us-east-1")
    response = ChatResult(generations=[ChatGeneration(message=AIMessage(content="test"))])
    planner = FakeListChatModel(responses=["test"])
    monkeypatch.setattr(db_agent, "get_db_llm", lambda: planner)
    monkeypatch.setattr(type(planner), "with_structured_output", lambda self, *a, **kw: self)

    client = Mock(spec=Client)
    with tracing_context(enabled=True, client=client), trace("test-turn") as turn:
        with patch("langchain_aws.ChatBedrockConverse._generate", return_value=response):
            await bedrock.ainvoke("synthetic input")
        await asyncio.to_thread(db_agent.determine_db_action, "synthetic input", "order_status", 1)

    assert [child.run_type for child in turn.child_runs] == ["llm", "llm"]
    assert {child.parent_run_id for child in turn.child_runs} == {turn.id}
    assert client.create_run.call_count == 3



def test_workflow_telemetry_keeps_labels_and_excludes_payloads(caplog):
    import logging

    from app.middleware.tracking import emit_workflow_turn

    with caplog.at_level(logging.INFO, logger="tracking"):
        emit_workflow_turn({
            "intent": "view_order_history", "raw_classifier_intent": "  OrdeR_History_Request  ",
            "semantic_confidence": 0.95, "is_continuation": True,
            "entity_keys": ["order_id", "private name"],
            "entities": {"order_id": "private value"}, "semantic_failure_type": "success",
            "pre_turn_workflow_domain": "order", "message": "private message",
        })
        emit_workflow_turn({"intent": "synthetic-person@example.test", "raw_classifier_intent": "private arbitrary text"})
    event, unexpected_intent = caplog.records
    assert event.raw_classifier_intent == "  OrdeR_History_Request  "
    assert event.semantic_confidence == 0.95
    assert event.is_continuation is True
    assert event.entity_keys == ["order_id"]
    assert event.semantic_failure_type == "success"
    assert event.pre_turn_workflow_domain == "order"
    assert "entities" not in event.__dict__
    assert "private message" not in str(event.__dict__)
    assert unexpected_intent.raw_classifier_intent == unexpected_intent.intent == "[redacted]"
