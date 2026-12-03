"""HTTP and PostgreSQL integration coverage for completed claim photo evidence."""

import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import BytesIO
from threading import Barrier
from uuid import UUID, uuid4

import jwt
import psycopg2
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from psycopg2.extensions import cursor

from app import claim_photos
from app.config import settings
from app.main import app
from scripts.rebuild_demo import DEFAULT_SCHEMA_PATH, main as rebuild_main, validate_demo_database_url
from scripts.seed_database import run_seed
from tests.conftest import _is_safe_test_database_dsn
from tests.test_demo_schema import _get_disposable_rebuild_dsn, require_test_owner

pytestmark = pytest.mark.requires_postgres


def _row(cur, query, params=()):
    cur.execute(query, params)
    return cur.fetchone()


def _completed_claim(cur, order_id, *, step="review", issue="damaged_or_defective", accessory=None):
    owner, status, delivered_at = _row(
        cur, "SELECT customer_id, status, delivered_at FROM public.orders WHERE id = %s", (order_id,),
    )
    chat_id, = _row(
        cur, "INSERT INTO public.conversations (session_id, customer_id) VALUES (%s, %s) RETURNING id",
        (str(uuid4()), owner),
    )
    claim_id, = _row(
        cur,
        """INSERT INTO public.order_triage_claims
           (conversation_id, customer_id, order_id, order_status, revision, step, issue, selected_lines, completed_at)
           SELECT %s, %s, %s, %s, 1, %s, %s,
                  jsonb_build_array(jsonb_build_object('line_id', id, 'quantity', 1, 'accessory', %s::text)), %s
           FROM public.order_items WHERE order_id = %s AND line_number = 1 RETURNING id""",
        (chat_id, owner, order_id, status, step, issue, accessory, delivered_at + timedelta(minutes=15), order_id),
    )
    return owner, claim_id


@pytest.fixture
def claims(test_postgres_dsn, monkeypatch):
    dsn = test_postgres_dsn
    if not _is_safe_test_database_dsn(dsn) or psycopg2.extensions.parse_dsn(dsn)["dbname"] == "intellisupport_demo":
        pytest.skip("Photo evidence requires a disposable loopback integration database.")

    monkeypatch.setattr(settings, "database_dsn", dsn)
    suffix = uuid4().hex
    with closing(psycopg2.connect(dsn)) as conn:
        with conn, conn.cursor() as cur:
            owners = [
                _row(cur, "INSERT INTO public.customers (name, email) VALUES (%s, %s) RETURNING id",
                     (label, f"{label}-{suffix}@example.test"))[0]
                for label in ("D07", "D19")
            ]
            product, = _row(
                cur, """INSERT INTO public.products (sku, name, category, price, warranty_months)
                        VALUES (%s, 'Test headphones', 'accessories', 200, 6) RETURNING id""", (suffix,),
            )
            orders = []
            for owner, payment_status in zip(owners, ("captured", "pending"), strict=True):
                order_id, = _row(
                    cur,
                    """INSERT INTO public.orders (customer_id, product_id, status, order_date, shipped_at, delivered_at)
                       VALUES (%s, %s, 'delivered', NOW() - interval '4 days',
                               NOW() - interval '3 days', NOW() - interval '12 hours')
                       RETURNING id""",
                    (owner, product),
                )
                orders.append(order_id)
                cur.execute(
                    """INSERT INTO public.order_items (order_id, line_number, product_id, quantity, unit_price_inr)
                       VALUES (%s, 1, %s, 1, 200)""", (order_id, product),
                )
                cur.execute(
                    """INSERT INTO public.payment_records
                       (order_id, customer_id, transaction_reference, status, amount, currency, payment_method)
                       VALUES (%s, %s, %s, %s, 200, 'INR', 'UPI')""",
                    (order_id, owner, f"{order_id}-{suffix}", payment_status),
                )
            d07, d19 = [_completed_claim(cur, order) for order in orders]
            incomplete = _completed_claim(cur, orders[0], step="lines")
        try:
            yield d07, d19, incomplete
        finally:
            with conn, conn.cursor() as cur:
                cur.execute("DELETE FROM public.customers WHERE id IN (%s, %s)", owners)
                cur.execute("DELETE FROM public.products WHERE id = %s", (product,))


def _auth(owner, role="customer"):
    token = jwt.encode(
        {"sub": str(owner), "role": role, "exp": datetime.now(timezone.utc) + timedelta(minutes=5)},
        settings.jwt_secret, algorithm=settings.jwt_algorithm,
    )
    return {"Authorization": f"Bearer {token}"}


def _path(claim):
    return f"/api/v1/claims/{claim[1]}/photos"


def _image(format="PNG", *, size=(20, 10), color="red", metadata=None):
    with BytesIO() as result, Image.new("RGB", size, color) as image:
        options = {}
        if metadata is not None:
            exif = Image.Exif()
            exif[270] = metadata
            options["exif"] = exif
        image.save(result, format=format, **options)
        return result.getvalue()


@pytest.fixture
def photo():
    return _image()


def _upload(claim, *photos, request_id=None, filename="../../original.txt"):
    return TestClient(app).post(
        _path(claim),
        headers={**_auth(claim[0]), "Idempotency-Key": str(request_id or uuid4())},
        files=[("photos", (filename, content, "application/octet-stream")) for content in photos],
    )


def _refresh(claim, *, request_id=None):
    headers = _auth(claim[0])
    if request_id is not None:
        headers["Idempotency-Key"] = str(request_id)
    return TestClient(app).get(_path(claim), headers=headers)


def _counts(dsn, claim):
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor() as cur:
        return _row(cur, """SELECT count(DISTINCT r.id), count(o.object_key) FROM public.claim_photo_receipts r
                            LEFT JOIN public.claim_photo_objects o ON o.receipt_id = r.id WHERE r.claim_id = %s""",
                    (claim[1],))


def test_d07_accepts_real_images_and_refreshes_safe_receipt(claims, test_postgres_dsn, photo):
    d07, _, _ = claims
    assert _refresh(d07).json() == {"status": "awaiting_photos"}
    metadata = "Unmodified original EXIF"
    jpeg = _image("JPEG", metadata=metadata)
    response = _upload(d07, jpeg, photo)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"status", "message", "receipt_id", "photo_count", "received_at"}
    assert body["status"] == "photos_received" and body["photo_count"] == 2
    assert body["message"] == "Photos received."
    assert _refresh(d07).json() == body
    assert _refresh(d07).headers["cache-control"] == "no-store"

    with closing(psycopg2.connect(test_postgres_dsn)) as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT o.object_key, o.original, o.image_format, r.evidence_step, r.attempt
               FROM public.claim_photo_objects o JOIN public.claim_photo_receipts r ON r.id = o.receipt_id
               WHERE r.id = %s AND r.claim_id = %s ORDER BY o.position""",
            (body["receipt_id"], d07[1]),
        )
        originals = cur.fetchall()
        assert [(bytes(raw), fmt, step, attempt) for _, raw, fmt, step, attempt in originals] == [
            (jpeg, "JPEG", "evidence_required", 1), (photo, "PNG", "evidence_required", 1),
        ]
        keys = {UUID(row[0]) for row in originals}
        assert len(keys) == 2 and all(key.version == 4 and str(key) not in response.text for key in keys)
        with Image.open(BytesIO(bytes(originals[0][1]))) as recovered:
            assert recovered.getexif()[270] == metadata

        for role in ("anon", "authenticated", "service_role"):
            assert _row(cur, """SELECT has_table_privilege(%s, 'public.claim_photo_objects', 'SELECT'),
                                       has_table_privilege(%s, 'public.claim_photo_receipts', 'SELECT')""",
                        (role, role)) == (False, False)


def test_keyed_refresh_confirms_only_the_requested_owned_claim_batch(claims, test_postgres_dsn, photo):
    d07, d19, _ = claims
    first_key, second_key = uuid4(), uuid4()
    first = _upload(d07, photo, request_id=first_key)
    assert first.status_code == 200
    assert _refresh(d07).json() == first.json()
    missing = _refresh(d07, request_id=second_key)
    assert missing.status_code == 200
    assert missing.json() == {"status": "awaiting_photos"}
    assert missing.headers["cache-control"] == "no-store"

    second = _upload(d07, _image(color="blue"), request_id=second_key)
    assert second.status_code == 200
    assert first.json()["receipt_id"] != second.json()["receipt_id"]
    assert _refresh(d07).json() == second.json()
    assert _refresh(d07, request_id=first_key).json() == first.json()
    assert _refresh(d07, request_id=second_key).json() == second.json()
    assert _refresh((d19[0], d07[1]), request_id=first_key).status_code == 404
    assert _refresh(d07, request_id="malformed").status_code == 422

    with closing(psycopg2.connect(test_postgres_dsn)) as conn, conn, conn.cursor() as cur:
        order_id, = _row(cur, "SELECT order_id FROM public.order_triage_claims WHERE id = %s", (d07[1],))
        other_claim = _completed_claim(cur, order_id)
    assert _refresh(other_claim, request_id=first_key).json() == {"status": "awaiting_photos"}


def test_d19_remains_specialist_review(claims, test_postgres_dsn, photo):
    _, d19, _ = claims
    for response in (_upload(d19, photo), _refresh(d19)):
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["next_step"] == "specialist_review" and "payment is still pending" in detail["message"]
    assert _counts(test_postgres_dsn, d19) == (0, 0)


def test_requires_customer_auth_and_owned_completed_claim(claims, test_postgres_dsn, photo):
    d07, d19, incomplete = claims
    assert TestClient(app).get(_path(d07)).status_code in {401, 403}
    assert TestClient(app).post(_path(d07)).status_code in {401, 403}
    assert TestClient(app).get(_path(d07), headers=_auth(d07[0], "agent")).status_code == 403
    cross_customer = (d19[0], d07[1])
    for denied in (cross_customer, incomplete, (d07[0], uuid4())):
        assert _upload(denied, photo).status_code == 404
        assert _refresh(denied).status_code == 404
    assert _counts(test_postgres_dsn, d07) == (0, 0)


@pytest.mark.parametrize("case", ["spoof", "gif", "truncated", "empty", "excess_files", "animated"])
def test_rejects_invalid_batch(claims, test_postgres_dsn, photo, case):
    d07, _, _ = claims
    if case == "animated":
        output = BytesIO()
        with Image.new("RGB", (10, 10), "red") as first, Image.new("RGB", (10, 10), "blue") as second:
            first.save(output, format="PNG", save_all=True, append_images=[second])
        files = [photo, output.getvalue()]
    else:
        files = {
            "spoof": [photo, b"this is plaintext"],
            "gif": [_image("GIF")],
            "truncated": [_image("JPEG")[:-25]],
            "empty": [b""],
            "excess_files": [photo] * (claim_photos.MAX_FILES + 1),
        }[case]
    response = _upload(d07, *files, filename="misleading.png")
    assert response.status_code == 422, response.text
    assert _counts(test_postgres_dsn, d07) == (0, 0)


@pytest.mark.parametrize("case", ["file_size", "batch_size", "wire_size", "pixel_count"])
def test_rejects_oversized_batch(claims, test_postgres_dsn, photo, case):
    d07, _, _ = claims
    if case == "file_size":
        files = [photo.ljust(claim_photos.MAX_FILE_BYTES + 1, b"\0")]
    elif case == "batch_size":
        files = [photo.ljust(4 * 1024**2 + 1, b"\0")] * 3
    elif case == "wire_size":
        files = [photo.ljust(claim_photos.MAX_BODY_BYTES, b"\0")]
    else:
        files = [_image(size=(4001, 4000))]
    response = _upload(d07, *files)
    assert response.status_code == 413, response.text
    assert _counts(test_postgres_dsn, d07) == (0, 0)


def test_request_id_replay_conflict_and_attempt_limit(claims, test_postgres_dsn, monkeypatch, photo):
    monkeypatch.setattr(settings, "claim_photo_max_attempts", 2)
    d07, _, _ = claims
    request_id = uuid4()
    first = _upload(d07, photo, request_id=request_id)
    assert first.status_code == 200
    second = _upload(d07, photo)
    assert second.status_code == 200 and second.json()["receipt_id"] != first.json()["receipt_id"]
    assert _refresh(d07).json() == second.json()

    replay = _upload(d07, photo, request_id=request_id, filename="renamed.jpg")
    assert replay.status_code == 200 and replay.json() == first.json()
    assert _upload(d07, _image(color="blue"), request_id=request_id).json()["detail"]["code"] == "request_id_conflict"
    rejected = _upload(d07, photo)
    assert rejected.status_code == 409 and rejected.json()["detail"]["code"] == "attempt_limit"
    assert _counts(test_postgres_dsn, d07) == (2, 2)


def test_reloads_eligibility_from_current_payment(claims, test_postgres_dsn, photo):
    d07, _, _ = claims
    assert _refresh(d07).status_code == 200
    with closing(psycopg2.connect(test_postgres_dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE public.payment_records SET status = 'pending' WHERE order_id =
               (SELECT order_id FROM public.order_triage_claims WHERE id = %s)""", (d07[1],),
        )
    response = _upload(d07, photo)
    assert response.status_code == 409 and response.json()["detail"]["next_step"] == "specialist_review"
    assert _counts(test_postgres_dsn, d07) == (0, 0)


@pytest.mark.parametrize("same_id", [False, True])
def test_simultaneous_submissions_serialize(claims, test_postgres_dsn, monkeypatch, photo, same_id):
    monkeypatch.setattr(settings, "claim_photo_max_attempts", 1)
    d07, _, _ = claims
    gate = Barrier(2, timeout=10)
    submit = claim_photos._submit

    def simultaneous(*args):
        gate.wait()
        return submit(*args)

    monkeypatch.setattr(claim_photos, "_submit", simultaneous)
    first_key = uuid4()
    second_key = first_key if same_id else uuid4()
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_upload, d07, photo, request_id=key) for key in (first_key, second_key)]
        responses = [future.result(timeout=20) for future in futures]
    assert sorted(response.status_code for response in responses) == ([200, 200] if same_id else [200, 409])
    if same_id:
        assert responses[0].json() == responses[1].json()
    assert _counts(test_postgres_dsn, d07) == (1, 1)


def test_failed_second_storage_write_rolls_back_receipt_files_and_attempt(claims, test_postgres_dsn, monkeypatch, photo):
    monkeypatch.setattr(settings, "claim_photo_max_attempts", 1)
    d07, _, _ = claims

    class FailSecondPhoto(cursor):
        def execute(self, query, params=None):
            if "INSERT INTO public.claim_photo_objects" in query and params[1] == 2:
                return super().execute(query, (*params[:2], "invalid", params[3]))
            return super().execute(query, params)

    connect = psycopg2.connect
    request_id = uuid4()
    with monkeypatch.context() as failure:
        failure.setattr(claim_photos.psycopg2, "connect", lambda *args, **kwargs: connect(
            *args, cursor_factory=FailSecondPhoto, **kwargs,
        ))
        response = _upload(d07, photo, photo, request_id=request_id)
        assert response.status_code == 503
        assert response.json() == {"detail": "Photo evidence is temporarily unavailable."}
    assert _counts(test_postgres_dsn, d07) == (0, 0)
    assert _refresh(d07).json() == {"status": "awaiting_photos"}
    assert _upload(d07, photo, photo, request_id=request_id).status_code == 200
    assert _counts(test_postgres_dsn, d07) == (1, 2)


def test_additive_migration_preserves_seeded_orders_and_claims(monkeypatch, photo):
    dsn = _get_disposable_rebuild_dsn()
    if not dsn:
        pytest.skip("Set the disposable demo database opt-in to verify migration against the seeded dataset.")
    validate_demo_database_url(dsn)
    monkeypatch.setenv("DEMO_DATABASE_URL", dsn)
    monkeypatch.setattr(settings, "database_dsn", dsn)
    schema = DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8")
    before, marker, _ = schema.partition("-- BEGIN CLAIM PHOTOS")
    assert marker

    with closing(psycopg2.connect(dsn)) as conn:
        with conn, conn.cursor() as cur:
            require_test_owner(conn, os.environ.get("DISPOSABLE_DEMO_RUN_ID"))
            assert _row(cur, "SELECT to_regclass('public.claim_photo_receipts')") == (None,)
            cur.execute(before)
        seed = run_seed()
        assert len(seed["orders"]) == 32
        with conn, conn.cursor() as cur:
            d07 = _completed_claim(cur, 7, issue="missing_contents", accessory="Ear tips")
            d19 = _completed_claim(cur, 19)
            cur.execute("SELECT * FROM public.order_triage_claims ORDER BY id")
            prior_claims = cur.fetchall()
        try:
            assert rebuild_main(["--add-claim-photos"]) == 0
            assert _upload(d07, photo).status_code == 200
            pending = _upload(d19, photo)
            assert pending.status_code == 409 and pending.json()["detail"]["next_step"] == "specialist_review"

            assert rebuild_main(["--add-claim-photos"]) == 0
            assert _refresh(d07).json()["status"] == "photos_received"
            assert run_seed(verify=True) == seed
            with conn, conn.cursor() as cur:
                cur.execute("SELECT * FROM public.order_triage_claims ORDER BY id")
                assert cur.fetchall() == prior_claims
        finally:
            with conn, conn.cursor() as cur:
                cur.execute("DELETE FROM public.conversations WHERE id IN "
                            "(SELECT conversation_id FROM public.order_triage_claims WHERE id IN (%s, %s))",
                            (d07[1], d19[1]))
                cur.execute("DROP TABLE IF EXISTS public.claim_photo_objects, public.claim_photo_receipts")
