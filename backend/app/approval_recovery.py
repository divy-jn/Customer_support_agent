"""Durable approval receipts for a single backend with a persistent spool volume.

Record identifiers before dispatch. Recovery only reads the operation receipt
or files an idempotent staff ticket. It never repeats an order mutation.
"""
import asyncio
import json
import logging
import sqlite3
import time
from contextlib import asynccontextmanager, closing, contextmanager, suppress
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid5

from app.agents.approval_service import reconcile_uncertain_operation
from app.config import settings
from app.tools import create_ticket

logger = logging.getLogger(__name__)
DELAYS = (5, 15, 45)
RETENTION = 7 * 86400


@contextmanager
def _store():
    path = settings.transcript_spool_path.with_name("approval-recovery.sqlite3")
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS recovery (
            operation_key TEXT PRIMARY KEY, session_id TEXT, customer_id INTEGER,
            approval_id TEXT, action TEXT, order_id INTEGER, due REAL,
            attempt INTEGER DEFAULT 0, outcome TEXT, updated REAL)""")
        yield db


def reserve(pending):
    now = time.time()
    with _store() as db:
        db.execute("""INSERT INTO recovery
            (operation_key,session_id,customer_id,approval_id,action,order_id,due,updated)
            VALUES (?,?,?,?,?,?,?,?)""",
            (pending["operation_key"], pending["session_id"], pending["customer_id"],
             pending["approval_id"], pending["action"], pending["params"]["order_id"], now + 90, now))


def finish(key, uncertain):
    with _store() as db:
        if uncertain:
            db.execute("UPDATE recovery SET due=? WHERE operation_key=? AND outcome IS NULL",
                       (time.time() + DELAYS[0], key))
        else:
            db.execute("DELETE FROM recovery WHERE operation_key=?", (key,))


def _receipt(row):
    details = {"action": row["action"], "approval_id": row["approval_id"],
               "params": {"order_id": row["order_id"]}, "operation_key": row["operation_key"]}
    status, text = json.loads(row["outcome"]) if row["outcome"] else (
        "uncertain", f"Checking the request for order #{row['order_id']}. Please wait before trying again.")
    return {"role": "agent", "content": text, "message_id": f"receipt-{row['operation_key']}-{status}",
            "timestamp": datetime.fromtimestamp(row["updated"], timezone.utc).isoformat(),
            "approval": {**details, "status": status, "authoritative": status in ("succeeded", "failed")}}


def restore(session_id, customer_id, history):
    if not settings.transcript_spool_path.with_name("approval-recovery.sqlite3").exists():
        return
    with _store() as db:
        rows = db.execute("SELECT * FROM recovery WHERE session_id=? AND customer_id=? ORDER BY updated",
                          (session_id, customer_id)).fetchall()
    for row in rows:
        receipt = _receipt(row)
        if not any((msg.get("approval") or {}).get("operation_key") == row["operation_key"]
                   and (msg["approval"].get("status") == receipt["approval"]["status"]
                        or msg["approval"].get("status") in ("succeeded", "failed", "review"))
                   for msg in history):
            history.append(receipt)


def _due():
    now = time.time()
    with _store() as db:
        db.execute("DELETE FROM recovery WHERE outcome IS NOT NULL AND updated < ?", (now - RETENTION,))
        return [dict(row) for row in db.execute(
            "SELECT * FROM recovery WHERE outcome IS NULL AND due <= ? ORDER BY due LIMIT 16", (now,))]


def _record(row, outcome):
    now = time.time()
    attempt = row["attempt"] + 1
    delay = DELAYS[attempt] if attempt < len(DELAYS) else 300
    with _store() as db:
        written = db.execute("""UPDATE recovery SET outcome=?, updated=?, attempt=?, due=?
            WHERE operation_key=? AND attempt=? AND outcome IS NULL""",
            (outcome, now, attempt, now + delay, row["operation_key"], row["attempt"]))
        if written.rowcount and outcome:
            return _receipt({**row, "outcome": outcome, "updated": now})


async def check(row):
    key, order = row["operation_key"], row["order_id"]
    approval = SimpleNamespace(action=row["action"], operation_key=key, params={"order_id": order})
    result = await reconcile_uncertain_operation(approval, row["customer_id"])
    if result:
        return json.dumps([result.status.value, result.response_text])
    if row["attempt"] + 1 < len(DELAYS):
        return None
    raw = await asyncio.to_thread(
        create_ticket, customer_id=row["customer_id"], order_id=order,
        subject=f"Verify {row['action'].replace('_', ' ')} for order #{order}",
        description=f"Outcome unknown. Check receipt {key} before taking any action.",
        priority="high", client_request_id=str(uuid5(NAMESPACE_URL, "approval-review/" + key)))
    ticket = json.loads(raw)
    if ticket.get("status") == "success" and type(ticket.get("ticket_id")) is int and ticket["ticket_id"] > 0:
        return json.dumps(["review", f"Support will verify order #{order} under ticket #{ticket['ticket_id']}. "
                           "Please wait for their update before trying again."])
    return None


async def run_once():
    from app.websocket.chat_handler import publish_receipt
    if not settings.transcript_spool_path.with_name("approval-recovery.sqlite3").exists():
        return
    for row in await asyncio.to_thread(_due):
        try:
            outcome = await asyncio.wait_for(check(row), timeout=15)
        except Exception:
            logger.exception("Approval verification unavailable")
            outcome = None
        receipt = await asyncio.to_thread(_record, row, outcome)
        if receipt:
            await publish_receipt(row["session_id"], row["customer_id"], receipt)


@asynccontextmanager
async def approval_recovery_worker():
    async def work():
        while True:
            await asyncio.sleep(3)
            try:
                await run_once()
            except Exception:
                logger.exception("Approval recovery will resume next cycle")

    task = asyncio.create_task(work())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
