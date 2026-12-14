"""Scope LangSmith payload filtering to the customer chat graph."""

import json
import logging
import os
import re
from contextlib import contextmanager
from functools import lru_cache

from langsmith import Client, tracing_context, utils

from app import CHAT_TRACE_MODES
from app.agents.routing_policy import telemetry_intent
from app.logging_security import redact_telemetry_text

logger = logging.getLogger("customer_support")

_PRIVATE_TEXT = re.compile(
    r"https?://\S+|\b(?:otp|passcode|password|pin|verification code)\b\s*(?:is\s+|[:=]\s*)?\S+"
    r"|\bBearer\s+\S+|\b\d{4,8}\b",
    re.IGNORECASE,
)


def _preview(text: str) -> str:
    filtered = redact_telemetry_text(text, limit=4096)
    return _PRIVATE_TEXT.sub("[REDACTED]", filtered)


def _chat_input(payload: dict) -> dict:
    message = payload.get("message")
    if isinstance(message, str):
        return {"message": _preview(message)}

    # Only the semantic router's latest user turn is safe to extract from a
    # model prompt. Other prompts can contain entire customer records.
    try:
        prompt = payload["messages"][0][-1]["kwargs"]["content"]
    except (KeyError, IndexError, TypeError):
        return {}
    if not isinstance(prompt, str):
        return {}
    _, marker, latest = prompt.rpartition('Customer\'s latest message: "')
    suffix = '"\n\nClassify this message and respond with a JSON object.'
    if not marker or not latest.endswith(suffix):
        return {}
    return {"message": _preview(latest.removesuffix(suffix))}


def _chat_output(payload: dict) -> dict:
    result = {}
    response = payload.get("response")
    if isinstance(response, str):
        result["response"] = _preview(response)
    intent = payload.get("intent")
    if "generations" in payload:
        try:
            text = payload["generations"][0][0]["text"]
            if isinstance(text, str):
                data = json.loads(text.strip().removeprefix("```json").strip("` \n"))
                if isinstance(data, dict):
                    intent = data.get("intent")
        except (KeyError, IndexError, TypeError, ValueError, RecursionError):
            return {}
    if isinstance(intent, str) and intent:
        result["intent"] = telemetry_intent(intent)
    return result


@lru_cache(maxsize=1)
def _chat_client() -> Client:
    # None delegates explicit hide/show settings to the SDK.
    return Client(
        hide_inputs=_chat_input if CHAT_TRACE_MODES["inputs"] == "redacted" else None,
        hide_outputs=_chat_output if CHAT_TRACE_MODES["outputs"] == "redacted" else None,
    )


@contextmanager
def chat_tracing():
    if utils.tracing_is_enabled() is not True:
        yield
        return
    try:
        client = _chat_client()
    except Exception:
        logger.warning("Could not initialize LangSmith chat tracing")
        with tracing_context(enabled=False):
            yield
        return
    with tracing_context(client=client, metadata={
        "git_sha": os.getenv("BUILD_GIT_SHA", "unknown"),
        "chat_inputs": CHAT_TRACE_MODES["inputs"],
        "chat_outputs": CHAT_TRACE_MODES["outputs"],
    }):
        yield
