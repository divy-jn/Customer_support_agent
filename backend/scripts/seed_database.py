"""Install or verify the curated demo on the explicitly selected local database.

From backend: python -m scripts.seed_database [--as-of ISO_TIME] [--verify]
A populated dataset is compared, never overwritten. To start a fresh demo use
the explicit rebuild command. Without --as-of, repeat runs reuse the D01 clock.
"""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

from psycopg2 import sql
from psycopg2.extras import Json, execute_values

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.generate_indian_dataset import generate_full_dataset
from scripts.rebuild_demo import (
    _connect_validated_target,
    _verify_open_database,
    get_demo_database_url,
    validate_demo_database_url,
)


def run_seed(as_of=None, verify=False, *, enable_demo_compensation=False):
    url = get_demo_database_url()
    target = validate_demo_database_url(url)
    with closing(_connect_validated_target(target, raw_url=url)) as conn, conn:
        conn.set_session(
            readonly=verify, isolation_level="REPEATABLE READ" if verify else "READ COMMITTED"
        )
        with conn.cursor() as cur:
            cur.execute("SET LOCAL search_path TO public, pg_catalog")
            _verify_open_database(cur)
            if not verify:
                cur.execute("SELECT pg_advisory_xact_lock(583902154)")
            cur.execute("SELECT order_date FROM public.orders WHERE id=1")
            existing = cur.fetchone()
            if as_of is None:
                as_of = (
                    existing[0] + timedelta(minutes=20) if existing else datetime.now(timezone.utc)
                )
            data = generate_full_dataset(as_of)
            # Only initialize an entirely empty dataset. A partial or different
            # installation gets a diagnostic and rolls back without being merged.
            tables = list(data)
            populated = False
            for table in tables:
                cur.execute(
                    sql.SQL("SELECT EXISTS(SELECT 1 FROM {})").format(sql.Identifier(table))
                )
                populated |= cur.fetchone()[0]
            for table, rows in data.items():
                columns = [key for key in rows[0] if key != "order_index"]
                fields = sql.SQL(", ").join(map(sql.Identifier, columns))
                name = sql.Identifier(table)
                expected = [tuple(row[key] for key in columns) for row in rows]
                if not verify and not populated:
                    values = [
                        tuple(Json(v) if isinstance(v, dict) else v for v in row)
                        for row in expected
                    ]
                    insert = sql.SQL("INSERT INTO {} ({}) VALUES %s").format(name, fields)
                    execute_values(cur, insert.as_string(conn), values)
                    # RESTART is transactional, unlike setval.
                    cur.execute("SELECT pg_get_serial_sequence(%s, 'id')::regclass::text", (table,))
                    sequence = cur.fetchone()[0].split(".")[-1]
                    cur.execute(
                        sql.SQL("ALTER SEQUENCE {} RESTART WITH {}").format(
                            sql.Identifier("public", sequence),
                            sql.Literal(max(row["id"] for row in rows) + 1),
                        )
                    )
                cur.execute(sql.SQL("SELECT {} FROM {} ORDER BY id").format(fields, name))
                if cur.fetchall() != expected:
                    raise ValueError(
                        f"{table} differs from the demo manifest at {as_of.isoformat()}"
                    )
            if enable_demo_compensation:
                if verify or populated:
                    raise ValueError("Demo compensation requires a fresh, empty local seed.")
                # Only the new synthetic captures are known to have zero prior payouts.
                cur.execute("""UPDATE public.payment_records SET compensation_history_complete = true
                               WHERE status = 'captured' AND transaction_reference LIKE 'DEMO-D%'""")
            return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", type=datetime.fromisoformat)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--enable-demo-compensation", action="store_true",
                        help="Enable resolution offers on a fresh local synthetic seed.")
    args = parser.parse_args()
    data = run_seed(args.as_of, args.verify, enable_demo_compensation=args.enable_demo_compensation)
    print("Verified:", ", ".join(f"{table}={len(rows)}" for table, rows in data.items()))
    print(" ".join(f"D{o['id']:02}=#{o['id']}" for o in data["orders"]))


if __name__ == "__main__":
    main()
