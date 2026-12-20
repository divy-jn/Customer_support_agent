"""Customer and staff support history with the disposable PostgreSQL fixture."""

from contextlib import closing
from uuid import uuid4

import psycopg2
from psycopg2.extras import Json
import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from tests.test_claim_photos import _auth, claims


@pytest.mark.requires_postgres
def test_private_history(test_postgres_dsn, claims, monkeypatch):
    monkeypatch.setattr(settings, "database_dsn", test_postgres_dsn)
    owner, other = claims[0][0], claims[1][0]
    with closing(psycopg2.connect(test_postgres_dsn)) as conn, conn, conn.cursor() as cur:
        for i in range(11):
            cur.execute("""INSERT INTO conversations (customer_id, session_id, transcript)
                           VALUES (%s, %s, %s) RETURNING id, session_id""",
                        (owner, str(uuid4()), Json([
                            {"role": "system", "content": "internal"},
                            {"role": "customer", "content": f"question {i}"},
                            {"role": "agent", "content": "answer", "approval": {"status": "pending"}},
                        ])))
            chat_id, session_id = cur.fetchone()
        cur.execute("""INSERT INTO conversations (customer_id, session_id, transcript, ended_at)
                       VALUES (%s, %s, %s, now()) RETURNING id""",
                    (other, str(uuid4()), Json([{"role": "customer", "content": "offline"}])))
        other_id, = cur.fetchone()
        cur.execute("""INSERT INTO tickets(customer_id,subject,description,status,resolution)
                       VALUES (%s,'Issue','Details','closed','Resolved') RETURNING id""", (owner,))
        ticket_id, = cur.fetchone()

    client = TestClient(app)
    base = "/api/v1/me"
    first = client.get(f"{base}/conversations", headers=_auth(owner))
    assert first.headers["cache-control"] == "private, no-store"
    assert first.json()["items"][0]["preview"] == "question 10"
    assert len(first.json()["items"]) == 10
    older = client.get(f"{base}/conversations", params={"before": first.json()["next"]}, headers=_auth(owner))
    assert older.json()["items"][0]["preview"] == "question 0"
    expected_messages = [
        {"role": "customer", "content": "question 10"}, {"role": "agent", "content": "answer"},
    ]
    for path in (f"{base}/tickets/{ticket_id}", f"{base}/conversations/{chat_id}"):
        assert client.get(path, headers=_auth(other)).status_code == 404
        assert client.get(path, headers=_auth(owner, "agent")).status_code == 403
        result = client.get(path, headers=_auth(owner))
        assert result.headers["cache-control"] == "private, no-store"
        if "tickets" in path:
            assert result.json()["resolution"] == "Resolved"
        else:
            assert result.json()["session_id"] == session_id
            assert result.json()["messages"] == expected_messages

    archive = "/api/v1/dashboard/conversations"
    staff = _auth(owner, "agent")
    for path in (archive, f"{archive}/{chat_id}"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=_auth(other)).status_code == 401
    all_chats = client.get(archive, headers=staff)
    assert all_chats.headers["cache-control"] == "private, no-store"
    assert all_chats.json()["items"][0]["id"] == other_id
    assert all_chats.json()["items"][0]["preview"] == "offline"
    assert "session_id" not in all_chats.json()["items"][0]
    page = client.get(archive, params={"customer_id": owner}, headers=staff).json()
    assert len(page["items"]) == 10
    assert all(chat["customer_id"] == owner for chat in page["items"])
    last = client.get(archive, params={"customer_id": owner, "before": page["next"]}, headers=staff).json()
    assert [item["preview"] for item in last["items"]] == ["question 0"]
    assert last["next"] is None
    detail = client.get(f"{archive}/{chat_id}", headers=staff)
    assert detail.headers["cache-control"] == "private, no-store"
    assert detail.json() == {"messages": expected_messages}
    assert client.get(f"{archive}/{other_id}", headers=_auth(owner, "admin")).status_code == 200
    assert client.get(f"{base}/conversations/{other_id}", headers=_auth(owner)).status_code == 404
