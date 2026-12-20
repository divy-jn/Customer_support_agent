"""Customer and staff support history. Never return live action cards."""

from contextlib import closing
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
import psycopg2
from psycopg2.extras import RealDictCursor

from app.config import settings
from app.dependencies import verify_agent_token, verify_customer_token

router = APIRouter(prefix="/me")
staff_router = APIRouter(prefix="/dashboard/conversations", dependencies=[Depends(verify_agent_token)])
Cursor = Annotated[int | None, Query(gt=0, le=2**63 - 1)]
Customer = Annotated[int, Depends(verify_customer_token)]
RecordId = Annotated[int, Path(gt=0, le=2**63 - 1)]
PAGE_SIZE = 10


def _read(response, sql, params):
    response.headers["Cache-Control"] = "private, no-store"
    try:
        dsn = settings.database_dsn or settings.database_url_sync
        dsn = dsn.replace("postgresql+psycopg2://", "postgresql://", 1)
        with closing(psycopg2.connect(dsn, connect_timeout=5)) as conn:
            conn.set_session(readonly=True)
            with conn.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SET LOCAL statement_timeout = '10s'")
                cursor.execute(sql, params)
                return cursor.fetchall()
    except (psycopg2.Error, ValueError) as exc:
        raise HTTPException(503, "Support history is temporarily unavailable.") from exc


def _chats(response, customer_id, before):
    rows = _read(response, """
        SELECT t.id, t.started_at, t.customer_id, c.name AS customer_name,
               left(jsonb_path_query_first(t.transcript,
                    '$[*] ? (@.role == "customer" && @.content.type() == "string")')->>'content', 100) AS preview
        FROM public.conversations t
        LEFT JOIN public.customers c ON c.id = t.customer_id
        WHERE (%s IS NULL OR t.customer_id = %s) AND (%s IS NULL OR t.id < %s)
          AND jsonb_typeof(t.transcript) = 'array'
          AND t.transcript @? '$[*] ? ((@.role == "customer" || @.role == "agent") && @.content.type() == "string")'
        ORDER BY t.id DESC LIMIT %s
    """, (customer_id, customer_id, before, before, PAGE_SIZE + 1))
    return {"items": rows[:PAGE_SIZE], "next": rows[PAGE_SIZE - 1]["id"] if len(rows) > PAGE_SIZE else None}


@router.get("/conversations")
def conversations(response: Response, owner: Customer, before: Cursor = None):
    page = _chats(response, owner, before)
    page["items"] = [{k: row[k] for k in ("id", "started_at", "preview")} for row in page["items"]]
    return page


@staff_router.get("")
def staff_conversations(response: Response, customer_id: Cursor = None, before: Cursor = None):
    return _chats(response, customer_id, before)


def _messages(row):
    return [
        {"role": item["role"], "content": item["content"]}
        for item in row["transcript"]
        if isinstance(item, dict) and item.get("role") in ("customer", "agent")
        and isinstance(item.get("content"), str) and item["content"].strip()
    ]


@router.get("/conversations/{conversation_id}")
def conversation(conversation_id: RecordId, response: Response, owner: Customer):
    rows = _read(response, """
        SELECT session_id, transcript FROM public.conversations
        WHERE customer_id = %s AND id = %s AND jsonb_typeof(transcript) = 'array'
    """, (owner, conversation_id))
    if not rows:
        raise HTTPException(404, "Conversation unavailable.")
    return {"session_id": rows[0]["session_id"], "messages": _messages(rows[0])}


@staff_router.get("/{conversation_id}")
def staff_conversation(conversation_id: RecordId, response: Response):
    rows = _read(response, """
        SELECT transcript FROM public.conversations
        WHERE id = %s AND jsonb_typeof(transcript) = 'array'
    """, (conversation_id,))
    if not rows:
        raise HTTPException(404, "Conversation unavailable.")
    return {"messages": _messages(rows[0])}


@router.get("/tickets/{ticket_id}")
def ticket(ticket_id: RecordId, response: Response, owner: Customer):
    rows = _read(response, """
        SELECT id, subject, description, status, updated_at,
               CASE WHEN status IN ('closed', 'closed_inactivity') THEN resolution END AS resolution
        FROM public.tickets WHERE customer_id = %s AND id = %s
    """, (owner, ticket_id))
    if not rows:
        raise HTTPException(404, "Ticket unavailable.")
    return rows[0]


@router.get("/resolutions")
def resolutions(response: Response, owner: Customer, offset: int = Query(0, ge=0, le=2**31 - 1)):
    """Return only this customer's accepted claims, including receipts from older chats."""
    rows = _read(response, """
        SELECT a.claim_id, a.order_id, a.amount_inr::text AS amount_inr,
               a.acceptance->>'accepted_at' AS accepted_at,
               a.acceptance->'option' AS option, a.acceptance->>'message' AS message
        FROM public.claim_resolution_acceptances a
        JOIN public.order_triage_claims c ON c.id = a.claim_id AND c.order_id = a.order_id
        WHERE c.customer_id = %s
        ORDER BY (a.acceptance->>'accepted_at')::timestamptz DESC, a.claim_id DESC
        LIMIT %s OFFSET %s
    """, (owner, PAGE_SIZE + 1, offset))
    return {"items": rows[:PAGE_SIZE], "next": offset + PAGE_SIZE if len(rows) > PAGE_SIZE else None}
