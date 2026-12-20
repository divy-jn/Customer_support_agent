"""Reproducible local demo database rebuild and target verification CLI.

Reads the target database exclusively from DEMO_DATABASE_URL. Never reads
backend/.env or falls back to SUPABASE_URL, DATABASE_PASSWORD, or TEST_POSTGRES_URL.

Usage (from backend/):
    python -m scripts.rebuild_demo --check-target
    python -m scripts.rebuild_demo --reset --confirm intellisupport_demo
"""

from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
import os
from pathlib import Path
import re
import sys
import urllib.parse

import psycopg2

REQUIRED_DB_NAME = "intellisupport_demo"
ALLOWED_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

DISALLOWED_LIBPQ_QUERY_PARAMS = {
    "host",
    "hostaddr",
    "port",
    "dbname",
    "database",
    "service",
    "servicefile",
    "passfile",
    "pgpassfile",
    "target_session_attrs",
}
ALLOWED_SAFE_QUERY_PARAMS = {
    "sslmode",
    "connect_timeout",
    "application_name",
}

# Ordered strictly from dependents to referenced parents so drops succeed without CASCADE.
APP_TABLES = (
    "order_delivery_disputes",
    "customer_credits",
    "claim_resolution_acceptances",
    "claim_worker_heartbeats",
    "claim_photo_routing_decisions",
    "claim_photo_review_routes",
    "claim_photo_reports",
    "claim_photo_authenticity_checks",
    "claim_photo_vision_checks",
    "claim_photo_matches",
    "claim_photo_analyses",
    "claim_photo_objects",
    "claim_photo_receipts",
    "order_triage_requests",
    "order_triage_claims",
    "pending_handoffs",
    "escalation_events",
    "session_escalation_state",
    "outbox_events",
    "idempotency_records",
    "conversations",
    "tickets",
    "payment_compensation_allocations",
    "payment_compensation_records",
    "payment_records",
    "order_cancellation_reasons",
    "order_items",
    "orders",
    "products",
    "staff_accounts",
    "customers",
)

APP_FUNCTIONS = (
    "public.lock_compensation_payment()",
    "public.load_claim_assessment(bigint, uuid)",
    "public.order_triage(bigint, text, uuid, bigint, jsonb)",
    "public.order_triage_issue_options(text)",
    "public.get_pending_handoff(bigint, uuid)",
    "public.complete_pending_handoff(bigint, uuid)",
    "public.enforce_tickets_closed_at()",
    "public.persist_conversation(text, bigint, jsonb, bigint, boolean, timestamptz, timestamptz)",
    "public.get_ticket_statistics()",
    "public.execute_idempotent_operation(bigint, uuid, text, text, text, jsonb)",
    "public.enqueue_outbox_event(text, text, text, text, text, jsonb)",
    "public.execute_ticket_mutation_with_outbox(bigint, uuid, text, text, text, jsonb, text, text, text, text, jsonb)",
    "public.execute_escalation_transition(bigint, uuid, text, text, jsonb, uuid)",
    "public.execute_release_transition(bigint, uuid, text, text, jsonb)",
    "public.enqueue_custom_email_outbox_event(bigint, uuid, bigint, text, jsonb, text, text, text, text, text)",
)


class UnsafeTargetError(ValueError):
    """Raised when DEMO_DATABASE_URL or libpq overrides fail safety validation."""


class RebuildDependencyError(RuntimeError):
    """Raised when an external database object depends on an application table."""


@dataclass(frozen=True)
class ValidatedDemoTarget:
    """Validated loopback demo database target without exposing credentials."""

    host: str
    port: int | None
    database: str
    user: str | None = None
    password: str | None = None
    safe_options: tuple[tuple[str, str], ...] = ()


def redact_connection_text(text: str, password: str | None = None, raw_url: str | None = None) -> str:
    """Redact passwords and URL userinfo from error messages."""
    redacted = text
    if raw_url:
        redacted = redacted.replace(raw_url, "[REDACTED_URL]")
    if password:
        redacted = redacted.replace(password, "[REDACTED]")
        encoded_pw = urllib.parse.quote(password, safe="")
        if encoded_pw:
            redacted = redacted.replace(encoded_pw, "[REDACTED]")
    redacted = re.sub(r"(postgres(?:ql)?://[^:/@\s]+:)([^@\s]+)(@)", r"\1[REDACTED]\3", redacted, flags=re.IGNORECASE)
    redacted = re.sub(r"\bpassword\s*=\s*(['\"]?).*?\1(?=\s|$)", "password=[REDACTED]", redacted, flags=re.IGNORECASE)
    return redacted


def _validate_libpq_env_overrides(target: ValidatedDemoTarget) -> None:
    """Reject conflicting or redirecting libpq environment overrides before connecting."""
    for var_name in ("PGSERVICE", "PGSERVICEFILE"):
        val = os.environ.get(var_name, "").strip()
        if val:
            raise UnsafeTargetError(
                f"Refusing connection because {var_name} is set and may override the validated target."
            )

    pg_hostaddr = os.environ.get("PGHOSTADDR", "").strip().lower()
    if pg_hostaddr:
        if target.host not in {"127.0.0.1", "::1"} or pg_hostaddr != target.host:
            raise UnsafeTargetError(
                "Refusing connection because PGHOSTADDR is set and does not match the validated loopback IP."
            )

    pg_host = os.environ.get("PGHOST", "").strip().lower()
    if pg_host and pg_host != target.host:
        raise UnsafeTargetError(
            f"Refusing connection because PGHOST='{pg_host}' conflicts with validated host '{target.host}'."
        )

    pg_db = os.environ.get("PGDATABASE", "").strip()
    if pg_db and pg_db != target.database:
        raise UnsafeTargetError(
            f"Refusing connection because PGDATABASE='{pg_db}' conflicts with '{target.database}'."
        )

    pg_port = os.environ.get("PGPORT", "").strip()
    if pg_port:
        try:
            parsed_pg_port = int(pg_port)
        except ValueError as exc:
            raise UnsafeTargetError("Invalid PGPORT environment override.") from exc
        if target.port is not None and parsed_pg_port != target.port:
            raise UnsafeTargetError(
                f"Refusing connection because PGPORT='{pg_port}' conflicts with target port '{target.port}'."
            )


def validate_demo_database_url(url: str | None) -> ValidatedDemoTarget:
    """Validate DEMO_DATABASE_URL and libpq overrides offline before any network connection.

    Requires:
    - Non-empty postgresql:// or postgres:// URL with no whitespace/fragments/multi-hosts
    - Explicit loopback host (localhost, 127.0.0.1, or ::1)
    - Database name path exactly '/intellisupport_demo'
    - No libpq target-override query parameters (host, hostaddr, port, dbname, service, etc.)
    - No conflicting PG* environment overrides
    """
    if not url or not isinstance(url, str) or not url.strip():
        raise UnsafeTargetError("DEMO_DATABASE_URL is not set.")

    raw = url.strip()
    if any(ch.isspace() for ch in raw):
        raise UnsafeTargetError("DEMO_DATABASE_URL must not contain whitespace.")
    if "://" not in raw:
        raise UnsafeTargetError(
            "DEMO_DATABASE_URL must be a postgresql:// or postgres:// URL targeting a loopback host."
        )

    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() not in {"postgresql", "postgres"}:
        raise UnsafeTargetError(
            f"Unsupported DEMO_DATABASE_URL scheme '{parsed.scheme}'; expected postgresql or postgres."
        )

    if parsed.fragment or parsed.params:
        raise UnsafeTargetError("Ambiguous DEMO_DATABASE_URL containing URL params or fragment is rejected.")

    _, sep, hostport = parsed.netloc.rpartition("@")
    if sep and "@" in parsed.netloc[: -len(hostport) - 1]:
        raise UnsafeTargetError("Ambiguous DEMO_DATABASE_URL netloc containing multiple '@' characters.")
    if "," in hostport or not hostport:
        raise UnsafeTargetError("Ambiguous or multi-host DEMO_DATABASE_URL is not permitted.")

    hostname = (parsed.hostname or "").strip().lower()
    if hostname not in ALLOWED_LOOPBACK_HOSTS:
        raise UnsafeTargetError(
            f"Refusing non-loopback target host '{hostname or '<missing>'}'. "
            "Only localhost, 127.0.0.1, or ::1 are permitted."
        )

    try:
        port = parsed.port
    except ValueError as exc:
        raise UnsafeTargetError("Invalid port in DEMO_DATABASE_URL.") from exc

    expected_hostport = f"[{hostname}]" if hostname == "::1" else hostname
    if port is not None:
        expected_hostport = f"{expected_hostport}:{port}"
    if hostport.lower() != expected_hostport:
        raise UnsafeTargetError("Ambiguous authority in DEMO_DATABASE_URL.")

    if parsed.path != f"/{REQUIRED_DB_NAME}":
        db_name = parsed.path.lstrip("/")
        raise UnsafeTargetError(
            f"Refusing target database '{db_name or '<missing>'}'. "
            f"Database name must be exactly '{REQUIRED_DB_NAME}'."
        )

    safe_options: list[tuple[str, str]] = []
    for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True):
        key_lower = key.strip().lower()
        if key_lower in DISALLOWED_LIBPQ_QUERY_PARAMS or key_lower not in ALLOWED_SAFE_QUERY_PARAMS:
            raise UnsafeTargetError(
                f"Disallowed or ambiguous query parameter '{key}' in DEMO_DATABASE_URL."
            )
        safe_options.append((key_lower, value))

    user = urllib.parse.unquote(parsed.username) if parsed.username is not None else None
    password = urllib.parse.unquote(parsed.password) if parsed.password is not None else None

    target = ValidatedDemoTarget(
        host=hostname,
        port=5432 if port is None else port,
        database=REQUIRED_DB_NAME,
        user=user,
        password=password,
        safe_options=tuple(safe_options),
    )
    _validate_libpq_env_overrides(target)
    return target


def get_demo_database_url() -> str | None:
    """Read DEMO_DATABASE_URL exclusively from process environment."""
    return os.environ.get("DEMO_DATABASE_URL")


def _connect_validated_target(target: ValidatedDemoTarget, raw_url: str | None = None):
    """Open psycopg2 connection using only validated target parameters and redact failures."""
    connect_kwargs: dict[str, object] = {
        "host": target.host,
        "dbname": target.database,
    }
    if target.host in {"127.0.0.1", "::1"}:
        connect_kwargs["hostaddr"] = target.host
    if target.port is not None:
        connect_kwargs["port"] = target.port
    if target.user is not None:
        connect_kwargs["user"] = target.user
    if target.password is not None:
        connect_kwargs["password"] = target.password
    for key, value in target.safe_options:
        connect_kwargs[key] = value

    try:
        return psycopg2.connect(**connect_kwargs)
    except psycopg2.Error as exc:
        port_display = target.port if target.port is not None else "default"
        safe_detail = redact_connection_text(str(exc), password=target.password, raw_url=raw_url)
        raise RuntimeError(
            f"Connection to {target.host}:{port_display}/{target.database} failed "
            f"({type(exc).__name__}): {safe_detail}"
        ) from None


def _verify_open_database(cur, expected_db: str = REQUIRED_DB_NAME) -> None:
    """Verify current_database() on the open connection before reading or mutating."""
    cur.execute("SELECT current_database()")
    row = cur.fetchone()
    actual_db = row[0] if row else None
    if actual_db != expected_db:
        raise UnsafeTargetError(
            f"Connected database '{actual_db}' does not match required '{expected_db}'."
        )


def check_demo_target(url: str | None = None) -> dict:
    """Validate target offline and perform a read-only inspection of the open DB."""
    raw_url = get_demo_database_url() if url is None else url
    target = validate_demo_database_url(raw_url)

    conn = _connect_validated_target(target, raw_url=raw_url)
    try:
        conn.set_session(readonly=True, autocommit=False)
        with conn.cursor() as cur:
            _verify_open_database(cur, target.database)
            cur.execute(
                """
                SELECT tablename
                FROM pg_catalog.pg_tables
                WHERE schemaname = 'public' AND tablename = ANY(%s)
                ORDER BY tablename
                """,
                (list(APP_TABLES),),
            )
            present_tables = [r[0] for r in cur.fetchall()]
        conn.rollback()
    finally:
        conn.close()

    return {
        "host": target.host,
        "port": target.port,
        "database": target.database,
        "present_tables": present_tables,
    }


def _ensure_application_roles(cur) -> None:
    """Create missing Supabase-compatible roles for vanilla local PostgreSQL."""
    cur.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'anon') THEN
                CREATE ROLE anon NOLOGIN;
            END IF;
            IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'authenticated') THEN
                CREATE ROLE authenticated NOLOGIN;
            END IF;
            IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'service_role') THEN
                CREATE ROLE service_role NOLOGIN;
            END IF;
        END
        $$;
        """
    )


def _drop_application_objects(cur) -> None:
    """Drop only application-owned tables and functions without CASCADE."""
    try:
        for table in APP_TABLES:
            cur.execute(f"DROP TABLE IF EXISTS public.{table};")
        for fn_sig in APP_FUNCTIONS:
            cur.execute(f"DROP FUNCTION IF EXISTS {fn_sig};")
    except psycopg2.errors.DependentObjectsStillExist as exc:
        raise RebuildDependencyError(
            "Rebuild aborted and rolled back: an external database object depends on an application table "
            f"({exc.pgerror.splitlines()[0] if exc.pgerror else type(exc).__name__})."
        ) from exc


def reset_demo_database(
    confirm: str | None,
    url: str | None = None,
    schema_path: Path = DEFAULT_SCHEMA_PATH,
) -> dict:
    """Rebuild application-owned objects inside a single rollback-safe transaction."""
    if confirm != REQUIRED_DB_NAME:
        raise UnsafeTargetError(
            f"Destructive reset requires --confirm {REQUIRED_DB_NAME}."
        )

    raw_url = get_demo_database_url() if url is None else url
    target = validate_demo_database_url(raw_url)
    schema_sql = Path(schema_path).read_text(encoding="utf-8")

    conn = _connect_validated_target(target, raw_url=raw_url)
    conn.autocommit = False
    try:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL search_path TO public, pg_catalog")
            _verify_open_database(cur, target.database)
            _ensure_application_roles(cur)
            _drop_application_objects(cur)
            cur.execute(schema_sql)
            cur.execute(
                """
                SELECT tablename
                FROM pg_catalog.pg_tables
                WHERE schemaname = 'public' AND tablename = ANY(%s)
                ORDER BY tablename
                """,
                (list(APP_TABLES),),
            )
            rebuilt_tables = [r[0] for r in cur.fetchall()]
            missing = set(APP_TABLES) - set(rebuilt_tables)
            if missing:
                raise RuntimeError(f"Incomplete application schema. Missing: {', '.join(sorted(missing))}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "host": target.host,
        "port": target.port,
        "database": target.database,
        "rebuilt_tables": rebuilt_tables,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check or rebuild the local intellisupport_demo PostgreSQL database."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--check-target",
        action="store_true",
        help="Validate DEMO_DATABASE_URL and inspect the target database read-only.",
    )
    mode.add_argument(
        "--reset",
        action="store_true",
        help="Drop and rebuild application-owned objects in DEMO_DATABASE_URL.",
    )
    mode.add_argument(
        "--add-order-triage",
        action="store_true",
        help="Install order triage on the local seeded demo without rebuilding or reseeding it.",
    )
    mode.add_argument(
        "--add-order-mutation-policy",
        action="store_true",
        help="Update the idempotent order mutation policy on the local demo.",
    )
    mode.add_argument(
        "--add-claim-photos",
        action="store_true",
        help="Install photo evidence storage on the local demo without rebuilding or reseeding it.",
    )
    mode.add_argument(
        "--add-claim-photo-verification",
        action="store_true",
        help="Install private photo analysis tables on the local demo without rebuilding or reseeding it.",
    )
    mode.add_argument(
        "--add-claim-photo-vision",
        action="store_true",
        help="Install private receipt vision checks on the local demo without rebuilding or reseeding it.",
    )
    mode.add_argument(
        "--add-claim-photo-authenticity",
        action="store_true",
        help="Install private photo authenticity results on the local demo without rebuilding or reseeding it.",
    )
    mode.add_argument(
        "--add-claim-photo-report",
        action="store_true",
        help="Install private receipt reports on the local demo without rebuilding or reseeding it.",
    )
    mode.add_argument(
        "--add-claim-photo-processing",
        action="store_true",
        help="Enable receipt processing progress on the local demo without rebuilding or reseeding it.",
    )
    mode.add_argument(
        "--add-claim-photo-routing",
        action="store_true",
        help="Enable receipt review handoffs on the local demo without rebuilding or reseeding it.",
    )
    mode.add_argument(
        "--add-claim-resolution-offers",
        action="store_true",
        help="Install the compensation ledger for read-only claim offers without reseeding.",
    )
    mode.add_argument(
        "--add-claim-refund-reconciliation",
        action="store_true",
        help="Install refund reconciliation queue links without reseeding.",
    )
    mode.add_argument(
        "--add-worker-recovery",
        action="store_true",
        help="Install claim retry tracking and worker heartbeats without reseeding.",
    )
    parser.add_argument(
        "--confirm",
        type=str,
        default=None,
        help=f"Must equal '{REQUIRED_DB_NAME}' when using --reset.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    try:
        if args.check_target:
            info = check_demo_target()
            port_display = info["port"] if info["port"] is not None else "default"
            print(
                f"Target OK (read-only): host={info['host']} port={port_display} "
                f"database={info['database']} tables={len(info['present_tables'])}/{len(APP_TABLES)}"
            )
            return 0

        if args.reset:
            info = reset_demo_database(confirm=args.confirm)
            port_display = info["port"] if info["port"] is not None else "default"
            print(
                f"Rebuild OK: host={info['host']} port={port_display} "
                f"database={info['database']} rebuilt_tables={len(info['rebuilt_tables'])}/{len(APP_TABLES)}"
            )
            return 0
        sections = (
            (args.add_order_triage, "ORDER TRIAGE"),
            (args.add_order_mutation_policy, "ORDER MUTATION POLICY"),
            (args.add_claim_photos, "CLAIM PHOTOS"),
            (args.add_claim_photo_verification, "CLAIM PHOTO VERIFICATION"),
            (args.add_claim_photo_vision, "CLAIM PHOTO VISION"),
            (args.add_claim_photo_authenticity, "CLAIM PHOTO AUTHENTICITY"),
            (args.add_claim_photo_report, "CLAIM PHOTO REPORT"),
            (args.add_claim_photo_processing, "CLAIM PHOTO PROCESSING"),
            (args.add_claim_photo_routing, "CLAIM PHOTO ROUTING"),
            (args.add_claim_resolution_offers, "CLAIM RESOLUTION OFFERS"),
            (args.add_claim_refund_reconciliation, "CLAIM REFUND RECONCILIATION"),
            (args.add_worker_recovery, "WORKER RECOVERY"),
        )
        if section := next((name for enabled, name in sections if enabled), None):
            raw_url = get_demo_database_url()
            target = validate_demo_database_url(raw_url)
            schema = DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8")
            _, start_marker, migration = schema.partition(f"-- BEGIN {section}")
            migration = migration.partition("\n")[2]
            migration, end_marker, _ = migration.partition(f"-- END {section}")
            if not start_marker or not end_marker:
                raise RuntimeError(f"Missing {section.lower()} schema section.")
            with closing(_connect_validated_target(target, raw_url=raw_url)) as conn, conn:
                with conn.cursor() as cur:
                    _verify_open_database(cur, target.database)
                    cur.execute(migration)
                    cur.execute("NOTIFY pgrst, 'reload schema'")
            print(f"{section.capitalize()} schema installed on the local demo.")
            return 0
    except UnsafeTargetError as exc:
        print(f"ERROR: {redact_connection_text(str(exc), raw_url=get_demo_database_url())}", file=sys.stderr)
        return 2
    except Exception as exc:
        safe_msg = redact_connection_text(str(exc), raw_url=get_demo_database_url())
        print(f"ERROR: Demo rebuild operation failed: {type(exc).__name__}: {safe_msg}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
