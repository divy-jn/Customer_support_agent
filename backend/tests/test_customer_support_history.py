"""Customer history isolation with the disposable PostgreSQL fixture."""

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
                           VALUES (%s, %s, %s) RETURNING id""",
                        (owner, str(uuid4()), Json([
                            {"role": "system", "content": "internal"},
                            {"role": "customer", "content": f"question {i}"},
                            {"role": "agent", "content": "answer", "approval": {"status": "pending"}},
                        ])))
            chat_id, = cur.fetchone()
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
    for path in (f"{base}/tickets/{ticket_id}", f"{base}/conversations/{chat_id}"):
        assert client.get(path, headers=_auth(other)).status_code == 404
        assert client.get(path, headers=_auth(owner, "agent")).status_code == 403
        result = client.get(path, headers=_auth(owner))
        assert result.headers["cache-control"] == "private, no-store"
        if "tickets" in path:
            assert result.json()["resolution"] == "Resolved"
        else:
            assert result.json()["messages"] == [
                {"role": "customer", "content": "question 10"}, {"role": "agent", "content": "answer"},
            ]
