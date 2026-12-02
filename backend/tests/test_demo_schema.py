"""Checkpoint A verification tests for schema constraints, RLS, tickets, and rebuild safety."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
import time
from unittest.mock import MagicMock, patch
import uuid

import psycopg2
import pytest

from app.models import TicketStatus
from scripts.rebuild_demo import (
    RebuildDependencyError,
    UnsafeTargetError,
    check_demo_target,
    main as rebuild_main,
    redact_connection_text,
    reset_demo_database,
    validate_demo_database_url,
)
from tests.conftest import _is_safe_test_database_dsn, get_test_postgres_dsn


def _get_disposable_rebuild_dsn() -> str | None:
    """Return disposable rebuild DSN only when explicitly opted in.

    Never reads DEMO_DATABASE_URL so ordinary pytest cannot touch an operator's demo DB.
    """
    if os.environ.get("RUN_DISPOSABLE_DEMO_REBUILD_TESTS", "").lower() not in {"1", "true", "yes"}:
        return None
    return os.environ.get("DISPOSABLE_DEMO_DATABASE_URL")


@pytest.fixture
def db_conn():
    """Transactional rollback-only PostgreSQL connection on the test database."""
    dsn = get_test_postgres_dsn()
    if not dsn or not _is_safe_test_database_dsn(dsn):
        pytest.skip("Real loopback PostgreSQL test database required (TEST_POSTGRES_URL or TEST_DB_PASSWORD).")
    with closing(psycopg2.connect(dsn)) as conn:
        conn.autocommit = False
        try:
            yield conn
        finally:
            conn.rollback()


# ──────────────────────────────────────────────
#  Unit tests (no network or database required)
# ──────────────────────────────────────────────

def test_ticket_status_includes_closed_inactivity():
    assert TicketStatus.CLOSED_INACTIVITY.value == "closed_inactivity"
    assert TicketStatus("closed_inactivity") is TicketStatus.CLOSED_INACTIVITY


@pytest.mark.parametrize(
    "bad_url",
    [
        None,
        "",
        "   ",
        "postgresql://postgres:pw@127.0.0.1:5433/intellisupport_demo with-space",
        "dbname=intellisupport_demo host=127.0.0.1 user=postgres",
        "http://127.0.0.1:5433/intellisupport_demo",
        "postgresql://postgres:secret@db.example.supabase.co:5432/postgres",
        "postgresql://postgres:secret@db.example.supabase.co:5432/intellisupport_demo",
        "postgresql://postgres:secret@10.0.0.12:5432/intellisupport_demo",
        "postgresql://postgres:secret@127.0.0.1:5433/postgres",
        "postgresql://postgres:secret@localhost:5433/other_db",
        "postgresql://postgres:secret@localhost:5433/",
        "postgresql://postgres:secret@localhost:5433/intellisupport_demo/extra",
        "postgresql://postgres:secret@127.0.0.1:5433,10.0.0.5:5432/intellisupport_demo",
        "postgresql://postgres:secret@127.0.0.1:5433/intellisupport_demo?host=evil.supabase.co",
        "postgresql://postgres:secret@127.0.0.1:5433/intellisupport_demo?hostaddr=10.0.0.5",
        "postgresql://postgres:secret@127.0.0.1:5433/intellisupport_demo?dbname=postgres",
        "postgresql://postgres:secret@127.0.0.1:5433/intellisupport_demo?port=5432",
        "postgresql://postgres:secret@127.0.0.1:5433/intellisupport_demo?service=prod",
        "postgresql://postgres:secret@127.0.0.1:5433/intellisupport_demo#fragment",
    ],
)
def test_unsafe_or_ambiguous_target_rejected_without_network(bad_url, monkeypatch):
    if bad_url is None:
        monkeypatch.delenv("DEMO_DATABASE_URL", raising=False)
    else:
        monkeypatch.setenv("DEMO_DATABASE_URL", bad_url)

    with patch("scripts.rebuild_demo.psycopg2.connect") as mock_connect:
        with pytest.raises(UnsafeTargetError):
            validate_demo_database_url(bad_url)
        with pytest.raises(UnsafeTargetError):
            check_demo_target()
        with pytest.raises(UnsafeTargetError):
            reset_demo_database(confirm="intellisupport_demo")
        assert rebuild_main(["--check-target"]) == 2
        assert rebuild_main(["--reset", "--confirm", "intellisupport_demo"]) == 2
        mock_connect.assert_not_called()


@pytest.mark.parametrize(
    ("env_key", "env_val"),
    [
        ("PGHOST", "evil.example.com"),
        ("PGHOSTADDR", "10.0.0.99"),
        ("PGDATABASE", "postgres"),
        ("PGPORT", "5432"),
        ("PGSERVICE", "production"),
        ("PGSERVICEFILE", "/tmp/pg_service.conf"),
    ],
)
def test_libpq_env_overrides_rejected_without_network(env_key, env_val, monkeypatch):
    url = "postgresql://postgres:pw@127.0.0.1:5433/intellisupport_demo"
    monkeypatch.setenv("DEMO_DATABASE_URL", url)
    monkeypatch.setenv(env_key, env_val)

    with patch("scripts.rebuild_demo.psycopg2.connect") as mock_connect:
        with pytest.raises(UnsafeTargetError):
            validate_demo_database_url(url)
        assert rebuild_main(["--check-target"]) == 2
        assert rebuild_main(["--reset", "--confirm", "intellisupport_demo"]) == 2
        mock_connect.assert_not_called()


def test_reset_requires_exact_confirmation_without_network(monkeypatch):
    monkeypatch.setenv(
        "DEMO_DATABASE_URL",
        "postgresql://postgres:postgres@127.0.0.1:5433/intellisupport_demo",
    )
    with patch("scripts.rebuild_demo.psycopg2.connect") as mock_connect:
        assert rebuild_main(["--reset"]) == 2
        assert rebuild_main(["--reset", "--confirm", "postgres"]) == 2
        mock_connect.assert_not_called()


def test_connect_uses_validated_kwargs_and_redacts_errors(monkeypatch, capsys):
    secret = "super-secret-demo-password"
    url = f"postgresql://postgres:{secret}@127.0.0.1:5433/intellisupport_demo?sslmode=disable"
    monkeypatch.setenv("DEMO_DATABASE_URL", url)
    for var in ("PGHOST", "PGHOSTADDR", "PGDATABASE", "PGPORT", "PGSERVICE", "PGSERVICEFILE"):
        monkeypatch.delenv(var, raising=False)

    mock_conn = MagicMock()
    mock_cur = mock_conn.cursor.return_value.__enter__.return_value
    mock_cur.fetchone.return_value = ("intellisupport_demo",)
    mock_cur.fetchall.return_value = []

    with patch("scripts.rebuild_demo.psycopg2.connect", return_value=mock_conn) as mock_connect:
        check_demo_target()
        kwargs = mock_connect.call_args.kwargs
        assert kwargs["host"] == "127.0.0.1"
        assert kwargs["hostaddr"] == "127.0.0.1"
        assert kwargs["port"] == 5433
        assert kwargs["dbname"] == "intellisupport_demo"
        assert kwargs["sslmode"] == "disable"

    with patch(
        "scripts.rebuild_demo.psycopg2.connect",
        side_effect=psycopg2.OperationalError(f"auth failed for {url} password={secret}"),
    ):
        rc = rebuild_main(["--check-target"])
        assert rc == 1
        err = capsys.readouterr().err
        assert secret not in err
        assert "[REDACTED" in err
        assert "127.0.0.1:5433/intellisupport_demo" in err

    assert secret not in redact_connection_text(f"error {url}", password=secret, raw_url=url)


def test_valid_loopback_target_urls_accepted(monkeypatch):
    for var in ("PGHOST", "PGHOSTADDR", "PGDATABASE", "PGPORT", "PGSERVICE", "PGSERVICEFILE"):
        monkeypatch.delenv(var, raising=False)

    for host in ("localhost", "127.0.0.1", "::1"):
        host_part = f"[{host}]" if host == "::1" else host
        target = validate_demo_database_url(
            f"postgresql://postgres:pw@{host_part}:5433/intellisupport_demo"
        )
        assert target.host == host
        assert target.port == 5433
        assert target.database == "intellisupport_demo"


# ──────────────────────────────────────────────
#  Schema constraint & RLS tests on PostgreSQL
# ──────────────────────────────────────────────

def _insert_customer(cur, suffix: str) -> int:
    cur.execute(
        "INSERT INTO public.customers (name, email) VALUES (%s, %s) RETURNING id;",
        (f"Schema Test {suffix}", f"schema_{suffix}@example.test"),
    )
    return cur.fetchone()[0]


def _insert_product(cur, sku: str, category: str = "electronics", price: float = 1999.00) -> int:
    cur.execute(
        """
        INSERT INTO public.products (sku, name, category, price, stock, warranty_months, in_box_accessories, description)
        VALUES (%s, %s, %s, %s, 10, 12, ARRAY['Manual'], 'Schema test item. 1-year warranty.')
        RETURNING id;
        """,
        (sku, f"Product {sku}", category, price),
    )
    return cur.fetchone()[0]


def test_products_rejects_duplicate_sku_and_invalid_category(db_conn):
    suffix = uuid.uuid4().hex[:8]
    sku = f"SKU-{suffix}"
    with db_conn.cursor() as cur:
        _insert_product(cur, sku, category="electronics")

        cur.execute("SAVEPOINT sp_dup_sku;")
        with pytest.raises(psycopg2.errors.UniqueViolation):
            _insert_product(cur, sku, category="electronics")
        cur.execute("ROLLBACK TO SAVEPOINT sp_dup_sku;")

        cur.execute("SAVEPOINT sp_bad_cat;")
        with pytest.raises(psycopg2.errors.CheckViolation):
            _insert_product(cur, f"BAD-{suffix}", category="General")
        cur.execute("ROLLBACK TO SAVEPOINT sp_bad_cat;")


def test_order_items_rejects_duplicate_line_numbers_and_computes_total(db_conn):
    suffix = uuid.uuid4().hex[:8]
    with db_conn.cursor() as cur:
        cust_id = _insert_customer(cur, suffix)
        prod_a = _insert_product(cur, f"A-{suffix}", category="electronics", price=1500.00)
        prod_b = _insert_product(cur, f"B-{suffix}", category="accessories", price=499.00)

        cur.execute(
            """
            INSERT INTO public.orders (customer_id, product_id, status)
            VALUES (%s, %s, 'active')
            RETURNING id;
            """,
            (cust_id, prod_a),
        )
        order_id = cur.fetchone()[0]

        cur.execute(
            """
            INSERT INTO public.order_items (order_id, line_number, product_id, quantity, unit_price_inr)
            VALUES (%s, 1, %s, 1, 1500.00), (%s, 2, %s, 2, 499.00);
            """,
            (order_id, prod_a, order_id, prod_b),
        )

        cur.execute(
            "SELECT SUM(quantity * unit_price_inr) FROM public.order_items WHERE order_id = %s;",
            (order_id,),
        )
        assert float(cur.fetchone()[0]) == pytest.approx(2498.00)

        cur.execute("SAVEPOINT sp_dup_line;")
        with pytest.raises(psycopg2.errors.UniqueViolation):
            cur.execute(
                """
                INSERT INTO public.order_items (order_id, line_number, product_id, quantity, unit_price_inr)
                VALUES (%s, 1, %s, 1, 499.00);
                """,
                (order_id, prod_b),
            )
        cur.execute("ROLLBACK TO SAVEPOINT sp_dup_line;")


def test_orders_coherent_lifecycle_timestamps_and_address_validation(db_conn):
    suffix = uuid.uuid4().hex[:8]
    valid_address = json.dumps(
        {
            "line1": "42 MG Road",
            "city": "Bengaluru",
            "state": "Karnataka",
            "postal_code": "560001",
            "country": "IN",
        }
    )
    with db_conn.cursor() as cur:
        cust_id = _insert_customer(cur, suffix)
        prod_id = _insert_product(cur, f"ORD-{suffix}", category="appliances")

        # Positive: minimal active order
        cur.execute(
            "INSERT INTO public.orders (customer_id, status) VALUES (%s, 'active') RETURNING id;",
            (cust_id,),
        )
        assert cur.fetchone()[0] is not None

        # Positive: active order with processing_started_at and valid IN address
        cur.execute(
            """
            INSERT INTO public.orders (
                customer_id, product_id, order_date, status, shipping_address, processing_started_at
            )
            VALUES (%s, %s, '2026-11-01T10:00:00Z', 'active', %s::jsonb, '2026-11-01T10:20:00Z')
            RETURNING id;
            """,
            (cust_id, prod_id, valid_address),
        )
        assert cur.fetchone()[0] is not None

        # Positive: shipped order with shipped_at (and no delivered_at)
        cur.execute(
            """
            INSERT INTO public.orders (
                customer_id, product_id, order_date, status, tracking_number,
                shipping_address, processing_started_at, shipped_at
            )
            VALUES (
                %s, %s, '2026-11-01T10:00:00Z', 'shipped', %s,
                %s::jsonb, '2026-11-01T11:00:00Z', '2026-11-01T14:00:00Z'
            )
            RETURNING id;
            """,
            (cust_id, prod_id, f"SHP-{suffix}", valid_address),
        )
        shipped_order_id = cur.fetchone()[0]

        # Negative: cancelling an already-shipped order is rejected by RPC and DB constraints
        req_id = str(uuid.uuid4())
        cancel_payload = {"status": "cancelled"}
        cancel_hash = hashlib.sha256(json.dumps(cancel_payload, sort_keys=True).encode()).hexdigest()
        cur.execute(
            "SELECT execute_idempotent_operation(%s, %s, 'cancel_order', %s, %s, %s::jsonb);",
            (cust_id, req_id, str(shipped_order_id), cancel_hash, json.dumps(cancel_payload)),
        )
        cancel_res = cur.fetchone()[0]
        assert "error" in cancel_res
        assert "Only active orders can be cancelled" in cancel_res["error"]

        cur.execute("SAVEPOINT sp_cancel_shipped_sql;")
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute(
                "UPDATE public.orders SET status = 'cancelled' WHERE id = %s;",
                (shipped_order_id,),
            )
        cur.execute("ROLLBACK TO SAVEPOINT sp_cancel_shipped_sql;")

        # Negative order state/timestamp combinations
        invalid_order_cases = [
            (
                "active_with_shipped_at",
                """
                INSERT INTO public.orders (customer_id, product_id, order_date, status, shipped_at)
                VALUES (%s, %s, '2026-11-01T10:00:00Z', 'active', '2026-11-01T12:00:00Z');
                """,
            ),
            (
                "active_with_delivered_at",
                """
                INSERT INTO public.orders (customer_id, product_id, order_date, status, delivered_at)
                VALUES (%s, %s, '2026-11-01T10:00:00Z', 'active', '2026-11-02T12:00:00Z');
                """,
            ),
            (
                "shipped_without_shipped_at",
                """
                INSERT INTO public.orders (customer_id, product_id, order_date, status)
                VALUES (%s, %s, '2026-11-01T10:00:00Z', 'shipped');
                """,
            ),
            (
                "shipped_with_delivered_at",
                """
                INSERT INTO public.orders (customer_id, product_id, order_date, status, shipped_at, delivered_at)
                VALUES (%s, %s, '2026-11-01T10:00:00Z', 'shipped', '2026-11-01T12:00:00Z', '2026-11-02T12:00:00Z');
                """,
            ),
            (
                "delivered_without_shipped_at",
                """
                INSERT INTO public.orders (customer_id, product_id, order_date, status, delivered_at)
                VALUES (%s, %s, '2026-11-01T10:00:00Z', 'delivered', '2026-11-02T10:00:00Z');
                """,
            ),
            (
                "delivered_without_delivered_at",
                """
                INSERT INTO public.orders (customer_id, product_id, order_date, status, shipped_at)
                VALUES (%s, %s, '2026-11-01T10:00:00Z', 'delivered', '2026-11-01T14:00:00Z');
                """,
            ),
            (
                "inverted_shipped_before_processing",
                """
                INSERT INTO public.orders (
                    customer_id, product_id, order_date, status, processing_started_at, shipped_at
                )
                VALUES (
                    %s, %s, '2026-11-01T10:00:00Z', 'shipped',
                    '2026-11-01T12:00:00Z', '2026-11-01T11:00:00Z'
                );
                """,
            ),
        ]
        for label, sql_stmt in invalid_order_cases:
            cur.execute(f"SAVEPOINT sp_{label};")
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute(sql_stmt, (cust_id, prod_id))
            cur.execute(f"ROLLBACK TO SAVEPOINT sp_{label};")

        # Negative shipping_address payloads
        bad_addresses = [
            {"line1": "42 MG Road", "city": "Bengaluru", "state": "Karnataka", "postal_code": 560001, "country": "IN"},
            {"line1": 42, "city": "Bengaluru", "state": "Karnataka", "postal_code": "560001", "country": "IN"},
            {"line1": "   ", "city": "Bengaluru", "state": "Karnataka", "postal_code": "560001", "country": "IN"},
            {"line1": "42 MG Road", "city": "Bengaluru", "state": "Karnataka", "postal_code": "56001", "country": "IN"},
            {"line1": "42 MG Road", "city": "Bengaluru", "state": "Karnataka", "postal_code": "560001", "country": "US"},
            {"line1": "42 MG Road", "city": "Bengaluru", "state": "Karnataka", "country": "IN"},
            ["not-an-object"],
        ]
        for idx, bad_addr in enumerate(bad_addresses):
            cur.execute(f"SAVEPOINT sp_bad_addr_{idx};")
            with pytest.raises(psycopg2.errors.CheckViolation):
                cur.execute(
                    "INSERT INTO public.orders (customer_id, status, shipping_address) VALUES (%s, 'active', %s::jsonb);",
                    (cust_id, json.dumps(bad_addr)),
                )
            cur.execute(f"ROLLBACK TO SAVEPOINT sp_bad_addr_{idx};")

        # Positive: delivered order + compatibility join
        cur.execute(
            """
            INSERT INTO public.orders (
                customer_id, product_id, order_date, status, tracking_number, shipping_address,
                processing_started_at, shipped_at, delivered_at
            )
            VALUES (
                %s, %s, '2026-11-01T10:00:00Z', 'delivered', %s, %s::jsonb,
                '2026-11-01T11:00:00Z', '2026-11-01T14:00:00Z', '2026-11-03T10:00:00Z'
            )
            RETURNING id;
            """,
            (cust_id, prod_id, f"TRK-{suffix}", valid_address),
        )
        order_id = cur.fetchone()[0]
        cur.execute(
            """
            SELECT o.id, p.name, p.category, c.email
            FROM public.orders o
            JOIN public.products p ON p.id = o.product_id
            JOIN public.customers c ON c.id = o.customer_id
            WHERE o.id = %s;
            """,
            (order_id,),
        )
        row = cur.fetchone()
        assert row is not None
        assert row[0] == order_id
        assert row[2] == "appliances"


def test_payment_records_rejects_mismatched_customer_ownership(db_conn):
    suffix = uuid.uuid4().hex[:8]
    with db_conn.cursor() as cur:
        owner_id = _insert_customer(cur, f"own_{suffix}")
        other_id = _insert_customer(cur, f"oth_{suffix}")
        prod_id = _insert_product(cur, f"PAY-{suffix}", category="audio_wearables", price=2999.00)

        cur.execute(
            "INSERT INTO public.orders (customer_id, product_id, status) VALUES (%s, %s, 'active') RETURNING id;",
            (owner_id, prod_id),
        )
        order_id = cur.fetchone()[0]

        cur.execute("SAVEPOINT sp_bad_owner;")
        with pytest.raises(psycopg2.errors.ForeignKeyViolation):
            cur.execute(
                """
                INSERT INTO public.payment_records (
                    order_id, customer_id, transaction_reference, status, amount, currency, payment_method
                )
                VALUES (%s, %s, %s, 'captured', 2999.00, 'INR', 'UPI');
                """,
                (order_id, other_id, f"TXN-BAD-{suffix}"),
            )
        cur.execute("ROLLBACK TO SAVEPOINT sp_bad_owner;")

        cur.execute(
            """
            INSERT INTO public.payment_records (
                order_id, customer_id, transaction_reference, status, amount, currency, payment_method
            )
            VALUES (%s, %s, %s, 'captured', 2999.00, 'INR', 'UPI')
            RETURNING id;
            """,
            (order_id, owner_id, f"TXN-OK-{suffix}"),
        )
        assert cur.fetchone()[0] is not None


def test_service_role_can_read_and_write_under_rls_while_customer_roles_denied(db_conn):
    suffix = uuid.uuid4().hex[:8]
    with db_conn.cursor() as cur:
        cust_id = _insert_customer(cur, f"rls_{suffix}")
        prod_id = _insert_product(cur, f"RLS-{suffix}", category="electronics", price=2500.00)
        cur.execute(
            "INSERT INTO public.orders (customer_id, product_id, status) VALUES (%s, %s, 'active') RETURNING id;",
            (cust_id, prod_id),
        )
        order_id = cur.fetchone()[0]
        cur.execute(
            """
            INSERT INTO public.order_items (order_id, line_number, product_id, quantity, unit_price_inr)
            VALUES (%s, 1, %s, 1, 2500.00);
            """,
            (order_id, prod_id),
        )

        # Negative customer-role checks
        for role in ("anon", "authenticated"):
            cur.execute(f"SAVEPOINT sp_deny_{role};")
            cur.execute(f"SET LOCAL ROLE {role};")
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                cur.execute("SELECT * FROM public.order_items WHERE order_id = %s;", (order_id,))
            cur.execute(f"ROLLBACK TO SAVEPOINT sp_deny_{role};")

        # Actual non-superuser service_role read + write under RLS
        cur.execute("SAVEPOINT sp_service_role;")
        cur.execute("SET LOCAL ROLE service_role;")
        cur.execute(
            "SELECT current_user, rolsuper, rolbypassrls FROM pg_catalog.pg_roles WHERE rolname = current_user;"
        )
        role_name, is_super, bypass_rls = cur.fetchone()
        assert role_name == "service_role"
        assert is_super is False

        cur.execute(
            """
            SELECT o.id, o.customer_id, oi.line_number, oi.unit_price_inr
            FROM public.orders o
            JOIN public.order_items oi ON oi.order_id = o.id
            WHERE o.id = %s AND o.customer_id = %s;
            """,
            (order_id, cust_id),
        )
        row = cur.fetchone()
        assert row is not None
        assert row[0] == order_id
        assert row[1] == cust_id
        assert row[2] == 1
        assert float(row[3]) == pytest.approx(2500.00)

        cur.execute(
            """
            INSERT INTO public.order_items (order_id, line_number, product_id, quantity, unit_price_inr)
            VALUES (%s, 2, %s, 1, 2500.00)
            RETURNING id;
            """,
            (order_id, prod_id),
        )
        assert cur.fetchone()[0] is not None
        cur.execute("ROLLBACK TO SAVEPOINT sp_service_role;")


def test_direct_sql_ticket_closure_retry_reopen_and_reclose(db_conn):
    suffix = uuid.uuid4().hex[:8]
    historical_close = datetime(2026, 10, 1, 10, 0, 0, tzinfo=timezone.utc)
    later_attempt = datetime(2026, 10, 2, 10, 0, 0, tzinfo=timezone.utc)

    with db_conn.cursor() as cur:
        cust_id = _insert_customer(cur, f"sqltkt_{suffix}")
        cur.execute(
            """
            INSERT INTO public.tickets (customer_id, subject, description, status)
            VALUES (%s, 'SQL closure lifecycle', 'Desc', 'open')
            RETURNING id, closed_at;
            """,
            (cust_id,),
        )
        ticket_id, initial_closed_at = cur.fetchone()
        assert initial_closed_at is None

        # 1. Close with a deliberately distinct historical timestamp T1
        cur.execute(
            "UPDATE public.tickets SET status = 'closed', closed_at = %s WHERE id = %s;",
            (historical_close, ticket_id),
        )
        cur.execute("SELECT status, closed_at FROM public.tickets WHERE id = %s;", (ticket_id,))
        status_1, closed_at_1 = cur.fetchone()
        assert status_1 == "closed"
        assert closed_at_1 == historical_close

        # 2. Terminal retry preserves T1 even if a new closed_at is passed
        cur.execute(
            "UPDATE public.tickets SET status = 'closed_inactivity', closed_at = %s WHERE id = %s;",
            (later_attempt, ticket_id),
        )
        cur.execute("SELECT status, closed_at FROM public.tickets WHERE id = %s;", (ticket_id,))
        status_retry, closed_at_retry = cur.fetchone()
        assert status_retry == "closed_inactivity"
        assert closed_at_retry == closed_at_1

        # 3. Reopening clears closed_at
        cur.execute(
            "UPDATE public.tickets SET status = 'in_progress' WHERE id = %s;",
            (ticket_id,),
        )
        cur.execute("SELECT status, closed_at FROM public.tickets WHERE id = %s;", (ticket_id,))
        status_reopen, closed_at_reopen = cur.fetchone()
        assert status_reopen == "in_progress"
        assert closed_at_reopen is None

        # 4. Next close records a new timestamp T2 != T1
        cur.execute(
            "UPDATE public.tickets SET status = 'closed' WHERE id = %s;",
            (ticket_id,),
        )
        cur.execute("SELECT status, closed_at FROM public.tickets WHERE id = %s;", (ticket_id,))
        status_2, closed_at_2 = cur.fetchone()
        assert status_2 == "closed"
        assert closed_at_2 is not None
        assert closed_at_2 > closed_at_1


def test_rpc_ticket_closure_retry_reopen_and_reclose():
    dsn = get_test_postgres_dsn()
    if not dsn or not _is_safe_test_database_dsn(dsn):
        pytest.skip("Real loopback PostgreSQL test database required (TEST_POSTGRES_URL or TEST_DB_PASSWORD).")

    suffix = uuid.uuid4().hex[:8]
    created_customer_id = None

    def _call_mutation_rpc(cur, cust_id: int, target: str, payload: dict, op: str = "update_ticket") -> dict:
        req_id = str(uuid.uuid4())
        payload_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        cur.execute(
            """
            SELECT execute_ticket_mutation_with_outbox(
                %s, %s, %s, %s, %s, %s::jsonb,
                NULL, NULL, NULL, NULL, NULL
            );
            """,
            (cust_id, req_id, op, target, payload_hash, json.dumps(payload)),
        )
        return cur.fetchone()[0]

    try:
        # Tx 1: Create customer and open ticket via public mutation RPC
        with closing(psycopg2.connect(dsn)) as conn:
            with conn.cursor() as cur:
                created_customer_id = _insert_customer(cur, f"rpctkt_{suffix}")
                res_create = _call_mutation_rpc(
                    cur,
                    created_customer_id,
                    "new",
                    {
                        "subject": "RPC closure lifecycle",
                        "description": "Initial",
                        "type": "inquiry",
                        "status": "open",
                        "priority": "low",
                        "channel": "chat",
                    },
                    op="create_ticket",
                )
                assert res_create["status"] == "success"
                ticket_id = res_create["ticket_id"]
            conn.commit()

        # Tx 2: Close via RPC to closed_inactivity -> T1
        with closing(psycopg2.connect(dsn)) as conn:
            with conn.cursor() as cur:
                res1 = _call_mutation_rpc(
                    cur,
                    created_customer_id,
                    str(ticket_id),
                    {"status": "closed_inactivity", "resolution": "Closed for inactivity"},
                )
                assert res1["status"] == "success"
                cur.execute("SELECT status, closed_at FROM public.tickets WHERE id = %s;", (ticket_id,))
                status_1, closed_at_1 = cur.fetchone()
                assert status_1 == "closed_inactivity"
                assert closed_at_1 is not None
            conn.commit()

        time.sleep(0.02)

        # Tx 3: Retry terminal transition via RPC -> preserves T1
        with closing(psycopg2.connect(dsn)) as conn:
            with conn.cursor() as cur:
                res_retry = _call_mutation_rpc(
                    cur,
                    created_customer_id,
                    str(ticket_id),
                    {"status": "closed", "resolution": "Retried close"},
                )
                assert res_retry["status"] == "success"
                cur.execute("SELECT status, closed_at FROM public.tickets WHERE id = %s;", (ticket_id,))
                status_retry, closed_at_retry = cur.fetchone()
                assert status_retry == "closed"
                assert closed_at_retry == closed_at_1
            conn.commit()

        # Tx 4: Reopen via RPC -> clears closed_at
        with closing(psycopg2.connect(dsn)) as conn:
            with conn.cursor() as cur:
                res_reopen = _call_mutation_rpc(
                    cur,
                    created_customer_id,
                    str(ticket_id),
                    {"status": "open"},
                )
                assert res_reopen["status"] == "success"
                cur.execute("SELECT status, closed_at FROM public.tickets WHERE id = %s;", (ticket_id,))
                status_reopen, closed_at_reopen = cur.fetchone()
                assert status_reopen == "open"
                assert closed_at_reopen is None
            conn.commit()

        time.sleep(0.02)

        # Tx 5: Next close via RPC -> records new T2 > T1
        with closing(psycopg2.connect(dsn)) as conn:
            with conn.cursor() as cur:
                res2 = _call_mutation_rpc(
                    cur,
                    created_customer_id,
                    str(ticket_id),
                    {"status": "closed", "resolution": "Closed again"},
                )
                assert res2["status"] == "success"
                cur.execute("SELECT status, closed_at FROM public.tickets WHERE id = %s;", (ticket_id,))
                status_2, closed_at_2 = cur.fetchone()
                assert status_2 == "closed"
                assert closed_at_2 is not None
                assert closed_at_2 > closed_at_1
            conn.commit()
    finally:
        if created_customer_id is not None:
            with closing(psycopg2.connect(dsn)) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM public.idempotency_records WHERE customer_id = %s;", (created_customer_id,))
                    cur.execute("DELETE FROM public.tickets WHERE customer_id = %s;", (created_customer_id,))
                    cur.execute("DELETE FROM public.customers WHERE id = %s;", (created_customer_id,))
                conn.commit()


# ──────────────────────────────────────────────
#  Opt-in disposable rebuild integration suite
# ──────────────────────────────────────────────

def require_test_owner(conn, run_id):
    """The disposable instance provisioner labels its new database with a fresh UUID."""
    if not run_id:
        raise ValueError("Missing disposable run ID")
    expected = f"intellisupport-test-{uuid.UUID(run_id)}"
    with conn.cursor() as cur:
        cur.execute("""SELECT shobj_description(oid, 'pg_database') FROM pg_database
                       WHERE datname = current_database()""")
        if cur.fetchone() != (expected,):
            raise ValueError("Database is not owned by this test run")


def test_unmarked_database_refused(db_conn):
    with pytest.raises(ValueError, match="not owned"):
        require_test_owner(db_conn, str(uuid.uuid4()))


def test_omitted_port_pinned(monkeypatch):
    url = "postgresql://localhost/intellisupport_demo"
    monkeypatch.delenv("PGPORT", raising=False)
    assert validate_demo_database_url(url).port == 5432
    monkeypatch.setenv("PGPORT", "5555")
    with pytest.raises(UnsafeTargetError):
        validate_demo_database_url(url)


def test_disposable_rebuild_preserves_unrelated_objects_and_rolls_back_on_dependency_or_sql_failure(tmp_path):
    disposable_url = _get_disposable_rebuild_dsn()
    if not disposable_url:
        pytest.skip(
            "Opt-in disposable rebuild tests require RUN_DISPOSABLE_DEMO_REBUILD_TESTS=1 "
            "and DISPOSABLE_DEMO_DATABASE_URL."
        )

    validate_demo_database_url(disposable_url)
    with closing(psycopg2.connect(disposable_url)) as owner_check:
        owner_check.set_session(readonly=True)
        require_test_owner(owner_check, os.environ.get("DISPOSABLE_DEMO_RUN_ID"))

    # 1. Fresh rebuild and second explicit rebuild succeed
    first = reset_demo_database(confirm="intellisupport_demo", url=disposable_url)
    assert first["database"] == "intellisupport_demo"
    assert "order_items" in first["rebuilt_tables"]

    # Create test-owned unrelated schema/table, unrelated public table, and sentinel app rows
    with closing(psycopg2.connect(disposable_url)) as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS demo_probe_ns;")
            cur.execute("CREATE TABLE IF NOT EXISTS demo_probe_ns.probe_items (id INT PRIMARY KEY, label TEXT);")
            cur.execute(
                "INSERT INTO demo_probe_ns.probe_items (id, label) VALUES (42, 'survives') ON CONFLICT (id) DO NOTHING;"
            )
            cur.execute("CREATE TABLE IF NOT EXISTS public.unrelated_probe_items (id INT PRIMARY KEY, note TEXT);")
            cur.execute("CREATE SEQUENCE public.demo_probe_seq")
            cur.execute("SELECT has_sequence_privilege('service_role','public.demo_probe_seq','USAGE')")
            before_privilege = cur.fetchone()
            cur.execute(
                "INSERT INTO public.unrelated_probe_items (id, note) VALUES (7, 'public_survives') ON CONFLICT (id) DO NOTHING;"
            )
            cur.execute(
                "INSERT INTO public.customers (id, name, email) VALUES (777, 'Before Fail', 'bf@example.test') ON CONFLICT (id) DO NOTHING;"
            )
            cur.execute(
                """
                INSERT INTO public.products (id, sku, name, category, price, stock, warranty_months)
                VALUES (777, 'PROBE-777', 'Probe Item', 'electronics', 999.00, 5, 12)
                ON CONFLICT (id) DO NOTHING;
                """
            )
            cur.execute(
                """
                INSERT INTO public.orders (id, customer_id, product_id, status)
                VALUES (777, 777, 777, 'active')
                ON CONFLICT (id) DO NOTHING;
                """
            )
            cur.execute(
                """
                INSERT INTO public.order_items (order_id, line_number, product_id, quantity, unit_price_inr)
                VALUES (777, 1, 777, 1, 999.00)
                ON CONFLICT (order_id, line_number) DO NOTHING;
                """
            )

    try:
        # 2. Failed schema.sql rebuild rolls back cleanly
        bad_schema = tmp_path / "broken_schema.sql"
        bad_schema.write_text(
            "CREATE TABLE public.should_not_commit (id INT);\nSELECT * FROM nonexistent_table;",
            encoding="utf-8",
        )
        with pytest.raises(psycopg2.Error):
            reset_demo_database(confirm="intellisupport_demo", url=disposable_url, schema_path=bad_schema)
        bad_schema.write_text("SELECT 1", encoding="utf-8")
        with pytest.raises(RuntimeError, match="Incomplete application schema"):
            reset_demo_database(confirm="intellisupport_demo", url=disposable_url, schema_path=bad_schema)

        with closing(psycopg2.connect(disposable_url)) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT name FROM public.customers WHERE id = 777;")
                assert cur.fetchone() == ("Before Fail",)
                cur.execute("SELECT label FROM demo_probe_ns.probe_items WHERE id = 42;")
                assert cur.fetchone() == ("survives",)
                cur.execute("SELECT note FROM public.unrelated_probe_items WHERE id = 7;")
                assert cur.fetchone() == ("public_survives",)

        # 3. Outside view dependent on public.orders prevents non-cascading drop and rolls back cleanly
        with closing(psycopg2.connect(disposable_url)) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute(
                    "CREATE OR REPLACE VIEW public.probe_orders_view AS SELECT id, status FROM public.orders;"
                )

        with pytest.raises(RebuildDependencyError):
            reset_demo_database(confirm="intellisupport_demo", url=disposable_url)

        with closing(psycopg2.connect(disposable_url)) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id, status FROM public.probe_orders_view WHERE id = 777;")
                assert cur.fetchone() == (777, "active")
                cur.execute("SELECT status FROM public.orders WHERE id = 777;")
                assert cur.fetchone() == ("active",)
                cur.execute("SELECT quantity FROM public.order_items WHERE order_id = 777 AND line_number = 1;")
                assert cur.fetchone() == (1,)

        # Drop the probe view, then confirm second explicit rebuild succeeds and unrelated objects survive
        with closing(psycopg2.connect(disposable_url)) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("DROP VIEW IF EXISTS public.probe_orders_view;")

        second = reset_demo_database(confirm="intellisupport_demo", url=disposable_url)
        assert second["rebuilt_tables"] == first["rebuilt_tables"]

        with closing(psycopg2.connect(disposable_url)) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT label FROM demo_probe_ns.probe_items WHERE id = 42;")
                assert cur.fetchone() == ("survives",)
                cur.execute("SELECT note FROM public.unrelated_probe_items WHERE id = 7;")
                assert cur.fetchone() == ("public_survives",)

                # Verify service_role works on this fresh disposable rebuild
                cur.execute("SELECT has_sequence_privilege('service_role','public.demo_probe_seq','USAGE')")
                assert cur.fetchone() == before_privilege
                cur.execute("SET LOCAL ROLE service_role;")
                cur.execute(
                    """
                    INSERT INTO public.customers (name, email)
                    VALUES ('Service Role Check', 'sr_disposable@example.test')
                    RETURNING id;
                    """
                )
                sr_cust_id = cur.fetchone()[0]
                cur.execute("SELECT name FROM public.customers WHERE id = %s;", (sr_cust_id,))
                assert cur.fetchone() == ("Service Role Check",)
            conn.rollback()

        info = check_demo_target(url=disposable_url)
        assert info["database"] == "intellisupport_demo"
        assert len(info["present_tables"]) == len(first["rebuilt_tables"])
    finally:
        # Clean up ONLY test-owned probe objects (never touch auth schema)
        with closing(psycopg2.connect(disposable_url)) as conn:
            conn.autocommit = True
            with conn.cursor() as cur:
                cur.execute("DROP VIEW IF EXISTS public.probe_orders_view;")
                cur.execute("DROP TABLE IF EXISTS public.unrelated_probe_items;")
                cur.execute("DROP SEQUENCE IF EXISTS public.demo_probe_seq;")
                cur.execute("DROP TABLE IF EXISTS demo_probe_ns.probe_items;")
                cur.execute("DROP SCHEMA IF EXISTS demo_probe_ns;")
