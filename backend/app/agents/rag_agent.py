"""
RAG Agent — answers customer questions using the Pinecone knowledge base.

Implements zero-hallucination by strictly grounding responses in
retrieved context. If no relevant context is found, the agent
explicitly says it doesn't have the information.
"""

import asyncio
import logging
import re
from app.rag.retriever import retrieve_as_context
from app.llm_factory import get_llm, model_for_telemetry
from app.middleware.tracking import track_llm_call


from app.skills.base import render_skill_prompt
from app.skills.policy import GLOBAL_SYSTEM_POLICY
from app.skills.registry import RAGSkill

logger = logging.getLogger(__name__)
RETRIEVAL_TIMEOUT_SECONDS = 5

RAG_SYSTEM_PROMPT = GLOBAL_SYSTEM_POLICY + "\n\n" + render_skill_prompt(RAGSkill)
RAG_SYSTEM_PROMPT += "\n\nCONTEXT:\n{context}"


_WINDOW = re.compile(r"\b(\d+)\s*[- ]?(?:calendar |business |working )?(days?|months?|years?|din)\b", re.I)
_START = re.compile(
    r"\b(?:from|after|since|following|starting (?:on|at))\s+(?:(?:the|your|original|date|day|of|order|was|is|it|you|receive|received)\s+)*"
    r"(purchas(?:e|ed)|delivery|delivered|receipt|approval|approved|issuance|issued)\b", re.I,
)


def _timing_supported(answer: str, context: str) -> bool:
    """Check explicit numeric windows and their start events in the same evidence sentence."""
    def windows(sentence):
        return {(n, unit.lower().rstrip("s").replace("din", "day")) for n, unit in _WINDOW.findall(sentence)}

    def starts(sentence):
        return {word.lower() for word in _START.findall(sentence)}

    def sentences(text):
        return re.split(r"[.!?\n]+", text.replace("*", "").replace("_", " "))

    evidence = [(windows(s), starts(s)) for s in sentences(context) if not s.startswith("--- Source:")]
    for sentence in sentences(answer):
        events = starts(sentence)
        durations = windows(sentence)
        if events and not any(events <= e and durations <= w for w, e in evidence):
            return False
        if any(not any(duration in w for w, _ in evidence) for duration in durations):
            return False
    return True


def get_rag_llm():
    """Get the LLM for generating RAG responses."""
    return get_llm(temperature=0.3)


async def generate_response(
    message: str,
    conversation_history: list[dict] = None,
    top_k: int = 5,
    *,
    context: str | None = None,
) -> dict:
    """
    Generate a RAG-grounded response to a customer query.

    Args:
        message: The customer's question.
        conversation_history: Previous messages for context.
        top_k: Number of knowledge base chunks to retrieve.
        context: Optional context from an approved knowledge base document.

    Returns:
        Dict with response text, sources used, and retrieval metadata.
    """
    # Step 1: Build conversation context text
    history_text = ""
    if conversation_history:
        recent = conversation_history[-6:]
        for msg in recent:
            role = "Customer" if msg.get("role") in ("customer", "user") else "Agent"
            history_text += f"{role}: {msg.get('content', '')}\n"

    # Step 2: Retrieve relevant context from Pinecone/Chroma
    # If there's history, append it to the message to give the retriever more context
    search_query = message
    if conversation_history and len(message.split()) < 4:
        last_agent_msg = next((
            turn.get("content", "") for turn in reversed(conversation_history)
            if turn.get("role") in ("agent", "assistant")
        ), "")
        if last_agent_msg:
            snippet = last_agent_msg.strip().split("\n")[0][:120]
            search_query = f"{snippet} {message}"

    try:
        if context is None:
            context = await asyncio.wait_for(
                asyncio.to_thread(retrieve_as_context, search_query, top_k=top_k),
                timeout=RETRIEVAL_TIMEOUT_SECONDS,
            )
        if not context or context.strip() in ("", "No relevant information found in the knowledge base."):
            return {
                "response": "I couldn't verify that in the knowledge base. Would you like a support agent to check?",
                "sources": [],
                "context_used": False,
            }

        system_prompt = RAG_SYSTEM_PROMPT.format(context=context)
        user_prompt = f"Conversation so far:\n{history_text}\n\n" if history_text else ""
        user_prompt += f"Customer's latest question: {message}"
        llm = get_rag_llm()
        with track_llm_call(model_for_telemetry(llm), "rag_node", user_prompt) as tracker:
            response = await llm.ainvoke([
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ])
            if not isinstance(response.content, str) or not response.content.strip():
                raise ValueError("Empty model response")
            tracker["output_text"] = response.content

        sources = _extract_sources(context)
        if not _timing_supported(response.content, context):
            return {
                "response": "I couldn't verify the exact timing in the policy. Would you like a support agent to check?",
                "sources": [], "context_used": False,
            }
        answer = response.content.strip()
        if len(sources) == 1 and sources[0].casefold() not in answer.casefold():
            answer += f"\n\nSource: {sources[0]}"
        return {
            "response": answer,
            "sources": sources,
            "context_used": True,
        }
    except Exception as e:
        logger.warning("Knowledge lookup failed (%s).", type(e).__name__)
        return {
            "response": "I apologize, but I'm experiencing a technical issue right now.",
            "sources": [],
            "context_used": False,
            "error": type(e).__name__,
        }


def _extract_sources(context: str) -> list[str]:
    """Extract source document names from the formatted context string."""
    sources = []
    for line in context.split("\n"):
        if line.startswith("--- Source:"):
            source_name = line.split("Source:")[1].split("(")[0].strip()
            if source_name not in sources:
                sources.append(source_name)
    return sources
