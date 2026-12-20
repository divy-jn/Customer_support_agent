"""
Semantic Router Agent (Phase B)
Classifies the semantic domain, intent, sentiment, and urgency of a customer message.
Outputs a strictly typed SemanticRouteResult.
"""

import json
import time
from app.agents.routing_policy import SEMANTIC_INTENTS, is_hinglish_eta
from app.llm_factory import get_llm, model_for_telemetry
from app.middleware.tracking import track_llm_call
from app.models import SemanticRouteResult, RouterDiagnostics, RouterFailureType


SEMANTIC_ROUTER_SYSTEM_PROMPT = """You are the Semantic Router for a Customer Support System.
Your job is to understand WHAT the customer needs semantically.

DO NOT answer the user's question. DO NOT try to solve their issue.
DO NOT decide which internal agent, database, or tool should handle the request.

Extract and output a JSON object exactly matching this schema:
{
  "domain": "general" | "product" | "order" | "payment" | "escalation" | "unknown",
  "intent": "<one allowed value for the chosen domain>",
  "sentiment": "positive" | "neutral" | "negative",
  "urgency": "low" | "medium" | "high" | "critical",
  "confidence": <float_between_0_and_1>,
  "is_continuation": <boolean>,
  "entities": {
     // Extracted entities like order_id, ticket_id, and product_name if explicitly mentioned
  }
}

Definitions:
- "general": Policies, FAQs, and account queries including ticket status and active tickets.
  Use "ticket_status" for the customer's own support cases, even if no ticket number is given.
- "product": Product features, tech support, specifications, warranty queries.
- "order": Order tracking, cancellations, delivery issues, and the customer's order history.
  Use "view_order_history" to list past orders, even if no order number is given.
- "payment": Billing, deductions, refunds, transaction failures, and accepted payment methods.
  Use "payment_method" for questions about which payment methods are accepted.
- "escalation": Severe complaints, explicit human handoff requests.

Choose exactly one intent from the list for the selected domain. If uncertain
about the specific intent, use the closest listed value for that domain.
If uncertain about the domain, use "unknown" for both domain and intent.

Set is_continuation to true only if the message depends on a prior turn. With no history or a new topic use false.
Use track_order for arrival estimates, including "kab tak aayega?". Use delivery_issue for a reported problem.

Allowed intents by domain:
""" + "\n".join(f"- {domain}: {', '.join(intents)}" for domain, intents in SEMANTIC_INTENTS.items())

def get_semantic_router_llm():
    return get_llm(temperature=0.1)

def parse_and_validate_semantic_output(raw_text: str, latency_ms: int) -> SemanticRouteResult:
    """Parses LLM output, enforcing the SemanticRouteResult schema and capturing failures."""
    text = raw_text.strip()
    # Strip markdown fences if present at boundary
    # #review: If LLM produces conversational pre-text before ```json, startswith check will fail.
    # A regex search for the JSON block is more resilient against conversational LLM output.
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    text = text.strip()
    
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        return SemanticRouteResult(
            domain="unknown",
            intent="unknown",
            sentiment="neutral",
            urgency="medium",
            confidence=0.0,
            diagnostics=RouterDiagnostics(
                failure_type=RouterFailureType.PARSER_ERROR,
                error_message=f"JSONDecodeError: {str(e)}",
                latency_ms=latency_ms,
                raw_response=text
            )
        )
        
    def invalid(reason: str) -> SemanticRouteResult:
        return SemanticRouteResult(
            domain="unknown", intent="unknown", sentiment="neutral",
            urgency="medium", confidence=0.0, is_continuation=False,
            diagnostics=RouterDiagnostics(
                failure_type=RouterFailureType.SCHEMA_VALIDATION_ERROR,
                error_message=reason, latency_ms=latency_ms, raw_response=text,
            ),
        )

    if not isinstance(data, dict):
        return invalid("Expected a JSON object")
    required = ("domain", "intent", "sentiment", "urgency", "confidence", "is_continuation")
    missing = [field for field in required if field not in data]
    if missing:
        return invalid(f"Missing required fields: {missing}")

    for field, values in (
        ("domain", SEMANTIC_INTENTS),
        ("sentiment", ("positive", "neutral", "negative")),
        ("urgency", ("low", "medium", "high", "critical")),
    ):
        if not isinstance(data[field], str) or data[field] not in values:
            return invalid(f"Invalid enum value: {field}={data[field]}")
    if not isinstance(data["intent"], str) or not data["intent"].strip():
        return invalid("Expected a non-empty intent")
    confidence = data["confidence"]
    if type(confidence) not in (int, float) or not 0 <= confidence <= 1:
        return invalid("Expected confidence between 0 and 1")
    if type(data["is_continuation"]) is not bool:
        return invalid("Expected a boolean is_continuation")
    if not isinstance(data.get("entities", {}), dict):
        return invalid("Expected an entities object")

    return SemanticRouteResult(
        domain=data["domain"],
        intent=data["intent"],
        sentiment=data["sentiment"],
        urgency=data["urgency"],
        confidence=float(data["confidence"]),
        is_continuation=data["is_continuation"],
        entities=data.get("entities", {}),
        diagnostics=RouterDiagnostics(
            failure_type=RouterFailureType.SUCCESS,
            latency_ms=latency_ms
        )
    )


async def classify_semantic_intent(message: str, conversation_history: list[dict] = None) -> SemanticRouteResult:
    """
    Classify the message and output a strongly typed SemanticRouteResult.
    Catches and safely categorizes system exceptions (transport, auth, rate limit, etc.).
    """
    # Chat persists the current message before routing. Include it only once.
    history = conversation_history or []
    if history and history[-1].get("role") in {"customer", "user"} and history[-1].get("content") == message:
        history = history[:-1]
    recent = [turn for turn in history[-6:] if turn.get("role") in
              {"user", "customer", "assistant", "agent"} and str(turn.get("content") or "").strip()]
    context = ""
    if recent:
        context = "Recent conversation context:\n"
        for msg in recent:
            role = msg.get("role", "unknown")
            content = msg.get("content", "")
            context += f"  [{role}]: {content}\n"
        context += "\n"

    prompt = f"""{context}Customer's latest message: "{message}"

Classify this message and respond with a JSON object."""

    start_time = time.time()
    try:
        llm = get_semantic_router_llm()
        with track_llm_call(model_for_telemetry(llm), "semantic_router", prompt) as tracker:
            response = await llm.ainvoke([
                {"role": "system", "content": SEMANTIC_ROUTER_SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ])
            tracker["output_text"] = response.content
            
        latency_ms = int((time.time() - start_time) * 1000)
        route = parse_and_validate_semantic_output(response.content, latency_ms)
        if not recent and route.is_continuation:
            route = route.model_copy(update={"is_continuation": False})
        if route.domain == "order" and route.intent == "delivery_issue" and is_hinglish_eta(message):
            route = route.model_copy(update={"intent": "track_order"})
        return route

    except Exception as e:
        latency_ms = int((time.time() - start_time) * 1000)
        error_type = type(e).__name__
        
        # Categorize the exception based on common error names
        # #review: Vertex AI / Google GenAI exceptions (e.g. ResourceExhausted, GoogleAPICallError)
        # default to INTERNAL_ERROR instead of RATE_LIMIT_ERROR / TRANSPORT_ERROR.
        failure_type = RouterFailureType.INTERNAL_ERROR
        if error_type in ("OpenAIAuthenticationError", "AuthenticationError", "PermissionDeniedError", "PermissionDenied"):
            failure_type = RouterFailureType.AUTHENTICATION_ERROR
        elif error_type in ("RateLimitError", "ResourceExhausted"):
            failure_type = RouterFailureType.RATE_LIMIT_ERROR
        elif error_type in ("APITimeoutError", "ReadTimeout", "Timeout", "TimeoutError"):
            failure_type = RouterFailureType.TIMEOUT_ERROR
        elif error_type in ("APIConnectionError", "ConnectError", "ConnectionError"):
            failure_type = RouterFailureType.TRANSPORT_ERROR
            
        return SemanticRouteResult(
            domain="unknown",
            intent="unknown",
            sentiment="neutral",
            urgency="medium",
            confidence=0.0,
            diagnostics=RouterDiagnostics(
                failure_type=failure_type,
                error_message=f"{error_type}: {str(e)[:200]}", # sanitize by truncating and dropping stacktrace
                latency_ms=latency_ms
            )
        )
