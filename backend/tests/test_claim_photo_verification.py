"""Private photo verification exercised against disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import ExifTags, Image, PngImagePlugin
import psycopg2
from psycopg2.extras import RealDictCursor
import pytest

from app import claim_photo_authenticity, claim_photo_verification as verifier, claim_photo_vision, tools
from app import claim_photo_routing
from app.config import settings
from app.main import app
from app.models import EscalationLifecycleStatus
from app.persistence import session as session_module
from app.websocket import chat_handler
from scripts.rebuild_demo import DEFAULT_SCHEMA_PATH, main as rebuild_main, validate_demo_database_url
from scripts.seed_database import run_seed
from tests.test_claim_photos import _auth, _completed_claim, _refresh, _upload, claims
from tests.test_demo_schema import _get_disposable_rebuild_dsn, require_test_owner
from tests.test_order_triage import request_action
from tests.test_order_triage_real import call_rpc
from tests.test_v2_websocket_approval_e2e import read_next_agent_response

pytestmark = pytest.mark.requires_postgres


def _image_data(*, format="PNG", inverted=False, exif=None, png_software=None):
    columns = (38, 197, 26, 214, 49, 180, 78, 168, 108)
    with Image.new("RGB", (144, 128)) as image, BytesIO() as buffer:
        levels = [
            (columns[x // 16] + 13 * (y // 16) % 29)
            for y in range(image.height) for x in range(image.width)
        ]
        if inverted:
            levels = [255 - level for level in levels]
        image.putdata([(level, level, level) for level in levels])
        opts = {} if exif is None else {"exif": exif}
        if png_software is not None:
            info = PngImagePlugin.PngInfo()
            info.add_text("Software", png_software)
            opts["pnginfo"] = info
        image.save(buffer, format=format, **opts)
        return buffer.getvalue()


def _rows(dsn, query, params=()):
    with closing(psycopg2.connect(dsn)) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(query, params)
        return [dict(row) for row in cur.fetchall()]


def _store(cur, claim, *images):
    cur.execute(
        """INSERT INTO public.claim_photo_receipts
           (claim_id, evidence_step, request_id, content_digest, attempt, photo_count)
           VALUES (%s, 'evidence_required', %s, %s, 1, %s) RETURNING id""",
        (claim[1], str(uuid4()), psycopg2.Binary(sha256(b"".join(images)).digest()), len(images)),
    )
    receipt_id, = cur.fetchone()
    keys = []
    for index, original in enumerate(images, start=1):
        cur.execute(
            """INSERT INTO public.claim_photo_objects (receipt_id, position, image_format, original)
               VALUES (%s, %s, %s, %s) RETURNING object_key""",
            (receipt_id, index, "JPEG" if original.startswith(b"\xff\xd8") else "PNG", psycopg2.Binary(original)),
        )
        keys.append(cur.fetchone()[0])
    return keys


def _matches(dsn, keys):
    return _rows(
        dsn,
        """SELECT * FROM public.claim_photo_matches WHERE object_a = ANY(%s::uuid[])
           AND object_b = ANY(%s::uuid[]) ORDER BY analysis_version, object_a, object_b""",
        (keys, keys),
    )


def test_exact_reuse_similarity_and_claim_order_scope(test_postgres_dsn, claims):
    dsn = test_postgres_dsn
    d07, d19, _ = claims
    original, encoded = _image_data(), _image_data(format="JPEG")
    unrelated = _image_data(inverted=True)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("SELECT order_id FROM public.order_triage_claims WHERE id = %s", (d07[1],))
        order_id, = cur.fetchone()
        same_order = _completed_claim(cur, order_id)
        first, repeat = _store(cur, d07, original, original)
        other_order, different, reencoded = _store(cur, d19, original, unrelated, encoded)
        other_claim, = _store(cur, same_order, original)
    keys = [first, repeat, other_order, different, reencoded, other_claim]
    assert verifier.run_batch(dsn, 3) == verifier.BatchResult(3, 0)
    assert verifier.run_batch(dsn, 3) == verifier.BatchResult(3, 0)

    results = {row["object_key"]: row for row in _rows(
        dsn, "SELECT * FROM public.claim_photo_analyses WHERE object_key = ANY(%s::uuid[])", (keys,),
    )}
    assert len(results) == 6
    assert bytes(results[first]["sha256"]) == bytes(results[other_order]["sha256"]) == sha256(original).digest()
    assert bytes(results[reencoded]["sha256"]) == sha256(encoded).digest() != sha256(original).digest()
    assert len(results[first]["dhash"]) == 64
    matches = _matches(dsn, keys)
    by_pair = {frozenset((row["object_a"], row["object_b"])): row for row in matches}
    assert len(matches) == len(by_pair) == 10
    assert all(row["object_a"] != row["object_b"] for row in matches)
    assert all(different not in pair for pair in by_pair)
    for key, scope in ((repeat, "same_claim"), (other_claim, "different_claim_same_order"), (other_order, "different_order")):
        match = by_pair[frozenset((first, key))]
        assert (match["kind"], match["scope"], match["hamming_distance"]) == ("exact_reuse", scope, 0)
    match = by_pair[frozenset((first, reencoded))]
    measured_distance = (int(results[first]["dhash"], 2) ^ int(results[reencoded]["dhash"], 2)).bit_count()
    assert match["kind"] == "visual_similarity" and match["scope"] == "different_order"
    assert match["hamming_distance"] == measured_distance <= verifier.NEAR_MATCH_DISTANCE


def test_flat_unrelated_images_do_not_create_visual_matches(test_postgres_dsn, claims):
    def flat(color):
        with Image.new("RGB", (24, 16), color) as image, BytesIO() as buffer:
            image.save(buffer, "PNG")
            return buffer.getvalue()

    dsn = test_postgres_dsn
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        keys = _store(cur, claims[0], flat("red"), flat("blue"))
    assert verifier.run_batch(dsn) == verifier.BatchResult(2, 0)
    assert _matches(dsn, keys) == []


def _exif(time, offset=None):
    exif = Image.Exif()
    exif[ExifTags.Base.Make] = "Unstored Camera Maker"
    exif[ExifTags.Base.Model] = "Unstored Camera Model"
    exif[ExifTags.Base.Software] = "Private Review Editor"
    exif[ExifTags.Base.ImageDescription] = "Unstored image description"
    exif[ExifTags.Base.DateTime] = "2026:12:04 00:00:00"
    nested = {ExifTags.Base.DateTimeOriginal: time, ExifTags.Base.LensModel: "Unstored Lens"}
    if offset is not None:
        nested[ExifTags.Base.OffsetTimeOriginal] = offset
    exif[ExifTags.IFD.Exif] = nested
    return exif


def test_persists_only_selected_metadata_and_compares_explicit_offsets(test_postgres_dsn, claims):
    dsn = test_postgres_dsn
    no_exif = _image_data()
    before = _image_data(exif=_exif("2026:12:02 13:15:00", "+05:30"))
    after = _image_data(exif=_exif("2026:12:02 03:30:00", "-05:00"))
    ambiguous = _image_data(exif=_exif("2026:12:02 13:15:00"))
    bad_offset = _image_data(exif=_exif("2026:12:02 13:15:00", "+25:00"), png_software="PNG Exporter")
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE public.orders SET order_date = '2026-11-29 08:00Z',
               shipped_at = '2026-11-30 08:00Z', delivered_at = '2026-12-02 08:00Z'
               WHERE id = (SELECT order_id FROM public.order_triage_claims WHERE id = %s)""",
            (claims[0][1],),
        )
        missing_key, before_key, after_key, ambiguous_key = _store(cur, claims[0], no_exif, before, after, ambiguous)
        invalid_key, = _store(cur, claims[1], bad_offset)
    assert verifier.run_batch(dsn) == verifier.BatchResult(5, 0)
    results = {row["object_key"]: row for row in _rows(
        dsn, "SELECT * FROM public.claim_photo_analyses WHERE object_key = ANY(%s::uuid[])",
        ([missing_key, before_key, after_key, ambiguous_key, invalid_key],),
    )}
    empty = results[missing_key]
    assert not empty["has_exif"] and empty["camera_fields"] == [] and empty["software_tags"] == {}
    assert empty["capture_local_time"] is None and empty["delivery_relation"] == "not_comparable"
    early = results[before_key]
    assert early["has_exif"] and set(early["camera_fields"]) == {"Make", "Model", "LensModel"}
    assert early["software_tags"] == {"exif_software": "Private Review Editor"}
    assert "Unstored" not in str(early)
    assert early["capture_local_time"] == datetime(2026, 12, 2, 13, 15)
    assert early["capture_offset_minutes"] == 330 and early["delivery_relation"] == "before_delivery"
    late = results[after_key]
    assert late["capture_offset_minutes"] == -300 and late["delivery_relation"] == "after_delivery"
    assert results[invalid_key]["software_tags"] == {
        "exif_software": "Private Review Editor", "png_software": "PNG Exporter",
    }
    for key in (ambiguous_key, invalid_key):
        row = results[key]
        assert row["capture_local_time"] == early["capture_local_time"]
        assert row["capture_offset_minutes"] is None and row["delivery_relation"] == "not_comparable"
    # Even a valid EXIF offset cannot make a missing or naive delivery timestamp comparable.
    assert verifier.analyze_image(before, None).delivery_relation == "not_comparable"
    assert verifier.analyze_image(before, datetime(2026, 12, 2, 8)).delivery_relation == "not_comparable"
    assert verifier.analyze_image(before, datetime(2026, 12, 2, 7, 45, tzinfo=timezone.utc)).delivery_relation == "at_delivery"


def test_versioned_reruns_leave_original_results_and_pairs_intact(test_postgres_dsn, claims, monkeypatch):
    dsn = test_postgres_dsn
    original = _image_data()
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        keys = _store(cur, claims[0], original, original)
    assert verifier.run_batch(dsn) == verifier.BatchResult(2, 0)
    query = """SELECT * FROM public.claim_photo_analyses WHERE object_key = ANY(%s::uuid[])
               ORDER BY analysis_version, object_key"""
    before_rows = _rows(dsn, query, (keys,))
    before_matches = _matches(dsn, keys)
    assert verifier.run_batch(dsn) == verifier.BatchResult(0, 0)
    assert _rows(dsn, query, (keys,)) == before_rows
    assert _matches(dsn, keys) == before_matches

    monkeypatch.setattr(verifier, "ANALYSIS_VERSION", 2)
    assert verifier.run_batch(dsn) == verifier.BatchResult(2, 0)
    assert verifier.run_batch(dsn) == verifier.BatchResult(0, 0)
    rows = _rows(dsn, query, (keys,))
    assert rows[:2] == before_rows and [row["analysis_version"] for row in rows] == [1, 1, 2, 2]
    assert _matches(dsn, keys)[:1] == before_matches
    assert [row["analysis_version"] for row in _matches(dsn, keys)] == [1, 2]


def test_partial_failure_rolls_back_one_image_and_is_retryable(test_postgres_dsn, claims, monkeypatch):
    dsn = test_postgres_dsn
    original = _image_data()
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        first, failing, last = _store(cur, claims[0], original, original, original)

    publish = verifier._publish

    def fail_after_publication(cur, key, *params):
        publish(cur, key, *params)
        if key == failing:
            cur.execute("SELECT 1 / 0")

    with monkeypatch.context() as simulate:
        simulate.setattr(verifier, "_publish", fail_after_publication)
        assert verifier.run_batch(dsn, 2) == verifier.BatchResult(1, 1)
    assert _matches(dsn, [first, failing, last]) == []
    failure = _rows(dsn, "SELECT * FROM public.claim_photo_analyses WHERE object_key = %s", (failing,))[0]
    assert failure["status"] == "retryable" and failure["sha256"] is None
    # Fresh work wins over retryable work when only one item fits in the batch.
    assert verifier.run_batch(dsn, 1) == verifier.BatchResult(1, 0)
    assert len(_matches(dsn, [first, last])) == 1
    assert verifier.run_batch(dsn, 1) == verifier.BatchResult(1, 0)
    assert len(_matches(dsn, [first, failing, last])) == 3
    assert verifier.run_batch(dsn) == verifier.BatchResult(0, 0)


def test_corrupt_legacy_image_does_not_stop_others_in_its_batch(test_postgres_dsn, claims):
    dsn = test_postgres_dsn
    original = _image_data()
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        first, invalid, last = _store(cur, claims[0], original, b"corrupt original", original)
    assert verifier.run_batch(dsn, 3) == verifier.BatchResult(2, 1)
    assert len(_matches(dsn, [first, invalid, last])) == 1
    pending, = _rows(dsn, "SELECT status, sha256 FROM public.claim_photo_analyses WHERE object_key = %s", (invalid,))
    assert pending == {"status": "retryable", "sha256": None}
    assert verifier.run_batch(dsn, 1) == verifier.BatchResult(0, 1)
    assert len(_matches(dsn, [first, invalid, last])) == 1


def test_concurrent_workers_persist_the_pair_once(test_postgres_dsn, claims, monkeypatch):
    dsn = test_postgres_dsn
    original = _image_data()
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        keys = _store(cur, claims[0], original, original)
    gate = Barrier(2, timeout=10)
    analyze = verifier.analyze_image

    def simultaneous(*args):
        gate.wait()
        return analyze(*args)

    monkeypatch.setattr(verifier, "analyze_image", simultaneous)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(verifier.run_batch, dsn, 2) for _ in range(2)]
        assert [job.result(timeout=20) for job in jobs] == [verifier.BatchResult(1, 0)] * 2
    assert len(_matches(dsn, keys)) == 1


def test_private_findings_stay_out_of_receipts_websocket_and_model_input(test_postgres_dsn, claims, monkeypatch):
    dsn = test_postgres_dsn
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    d07, d19, _ = claims
    original = _image_data(exif=_exif("2026:12:02 13:15:00", "+05:30"), png_software="Midjourney")
    response = _upload(d07, original)
    assert response.status_code == 200
    receipt = response.json()
    requested = _rows(dsn, """SELECT r.request_id, chat.session_id, chat.session_revision
                              FROM public.claim_photo_receipts r
                              JOIN public.order_triage_claims claim ON claim.id = r.claim_id
                              JOIN public.conversations chat ON chat.id = claim.conversation_id
                              WHERE r.id = %s""", (receipt["receipt_id"],))[0]
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        _store(cur, d19, original)
    assert verifier.run_batch(dsn) == verifier.BatchResult(2, 0)
    observation = {"status": "inconclusive", "observation": "Private vision finding", "photo_positions": [1]}
    fake_vision = SimpleNamespace(
        model_id="synthetic-private-vision",
        analyze=lambda *_: json.dumps(dict.fromkeys(("product_model", "reported_issue", "invoice_label"), observation)),
    )
    assert claim_photo_vision.run_batch(dsn, fake_vision) == claim_photo_vision.BatchResult(2, 0)
    local = claim_photo_authenticity.LocalMetadataDetector()
    assert claim_photo_authenticity.run_batch(dsn, local) == claim_photo_authenticity.BatchResult(2, 0)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO public.tickets (customer_id, subject, description)
                       VALUES (%s, 'Evidence review', 'Internal test') RETURNING id""", (d07[0],))
        ticket, = cur.fetchone()
        cur.execute("UPDATE public.conversations SET ticket_id = %s WHERE session_id = %s",
                    (ticket, requested["session_id"]))
    assert claim_photo_routing.run_batch(dsn, local.identity, batch_size=8) == claim_photo_routing.BatchResult(2, 0)
    progress_response = TestClient(app).get(
        f"/api/v1/claims/{d07[1]}/photo-receipts/{receipt['receipt_id']}/processing-status", headers=_auth(d07[0]),
    )
    assert progress_response.status_code == 200
    assert progress_response.json() == {
        "receipt_id": receipt["receipt_id"], "processing_status": "review_complete",
        "specialist_review_requested": True,
    }
    staff = TestClient(app).get(
        f"/api/v1/tickets/{ticket}/photo-receipts/{receipt['receipt_id']}/report", headers=_auth(1, "agent"),
    )
    assert staff.status_code == 200 and staff.json()["verification_status"] == "FLAGGED"
    assert _refresh(d07).json() == _refresh(d07, request_id=requested["request_id"]).json() == receipt
    assert _refresh((d19[0], d07[1]), request_id=requested["request_id"]).status_code == 404
    for row in _rows(
        dsn,
        """SELECT role, has_table_privilege(role, 'public.claim_photo_analyses', 'SELECT') AS analysis,
                        has_table_privilege(role, 'public.claim_photo_matches', 'SELECT') AS matches,
                        has_table_privilege(role, 'public.claim_photo_vision_checks', 'SELECT') AS vision,
                        has_table_privilege(role, 'public.claim_photo_authenticity_checks', 'SELECT') AS authenticity,
                        has_table_privilege(role, 'public.claim_photo_reports', 'SELECT') AS report,
                        has_table_privilege(role, 'public.claim_photo_review_routes', 'SELECT') AS routing
           FROM unnest(ARRAY['anon', 'authenticated', 'service_role']) AS roles(role)""",
    ):
        assert not any(row[field] for field in ("analysis", "matches", "vision", "authenticity", "report", "routing"))

    def rpc(name, params):
        def execute():
            if name == "order_triage":
                data = call_rpc(dsn, params["p_customer_id"], params["p_session_id"], None)
            else:
                assert name == "load_claim_assessment"
                with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
                    cur.execute("SET LOCAL ROLE service_role")
                    cur.execute("SELECT public.load_claim_assessment(%s, %s)",
                                (params["p_customer_id"], params["p_claim_id"]))
                    data, = cur.fetchone()
            return SimpleNamespace(data=data)
        return SimpleNamespace(execute=execute)

    def table(name):
        rows = {
            "conversations": [{"customer_id": d07[0], "session_revision": requested["session_revision"], "transcript": []}],
            "customers": [{"name": "Mira"}],
        }
        query = Mock()
        query.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(data=rows[name])
        return query

    monkeypatch.setattr(tools, "supabase", SimpleNamespace(rpc=rpc, table=table))
    monkeypatch.setattr(session_module, "redis_client", None)
    monkeypatch.setattr(session_module, "session_store", session_module.SessionStore())
    monkeypatch.setattr(chat_handler, "session_store", session_module.session_store)
    monkeypatch.setattr(chat_handler, "get_pending_handoff", lambda *_: None)
    monkeypatch.setattr("app.persistence.escalation.ensure_durable_escalation_state",
                        lambda *_: EscalationLifecycleStatus.NONE)
    monkeypatch.setattr(settings, "agent_architecture_mode", "v2_all")
    graph = AsyncMock(return_value={"intent": "faq", "response": "I can help with that."})
    monkeypatch.setattr(chat_handler.domain_support_graph, "ainvoke", graph)

    token = _auth(d07[0])["Authorization"].removeprefix("Bearer ")
    with TestClient(app).websocket_connect(f"/ws/chat/{requested['session_id']}?token={token}") as socket:
        welcome = socket.receive_json()
        assert welcome["order_triage"]["state"]["claim_id"] == d07[1]
        socket.send_json(request_action("assess_claim", 1, claim_id=d07[1]))
        assessment = socket.receive_json()["assessment"]
        assert set(assessment) == {"claim_id", "next_step", "message", "policy_version"}
        assert assessment["next_step"] == "evidence_required"
        socket.send_json({"message": "What is your return policy?", "client_request_id": str(uuid4())})
        answer = read_next_agent_response(socket)
        assert answer["type"] == "agent_response"
    graph.assert_awaited_once()
    for payload in (receipt, progress_response.json(), welcome, assessment, answer, graph.await_args.args[0]):
        wire = json.dumps(payload, default=str)
        for private in ("sha256", "dhash", "exact_reuse", "camera_fields", "software_tags", "delivery_relation",
                        "Private Review Editor", sha256(original).hexdigest(), "Private vision finding",
                        "synthetic-private-vision", "product_model", "reported_issue", "invoice_label",
                        "Midjourney", "local_metadata", "ai_generation", "digital_editing",
                        "verification_status", "risk_score", "authenticity_summary", "report_version",
                        "checks_complete", "source_versions", "duplicate_matches", "cross_order_exact"):
            assert private not in wire


def test_additive_migration_backfills_existing_originals(monkeypatch):
    dsn = _get_disposable_rebuild_dsn()
    if not dsn:
        pytest.skip("Set the disposable demo database opt-in to test photo verification migration.")
    validate_demo_database_url(dsn)
    monkeypatch.setenv("DEMO_DATABASE_URL", dsn)
    monkeypatch.setattr(settings, "database_dsn", dsn)
    before, marker, _ = DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8").partition("-- BEGIN CLAIM PHOTO VERIFICATION")
    assert marker
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        require_test_owner(conn, os.environ.get("DISPOSABLE_DEMO_RUN_ID"))
        cur.execute(before)
        cur.execute("SELECT to_regclass('public.claim_photo_analyses')")
        assert cur.fetchone() == (None,)
    seed = run_seed()
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        claim = _completed_claim(cur, 7)
    original = _image_data()
    receipt = _upload(claim, original)
    assert receipt.status_code == 200
    try:
        assert rebuild_main(["--add-claim-photo-verification"]) == 0
        assert rebuild_main(["--add-claim-photo-verification"]) == 0
        assert verifier.main(["--batch-size", "1"]) == 0
        row, = _rows(
            dsn, """SELECT obj.original, result.sha256, result.status FROM public.claim_photo_objects obj
                    JOIN public.claim_photo_analyses result USING (object_key) WHERE obj.receipt_id = %s""",
            (receipt.json()["receipt_id"],),
        )
        assert bytes(row["original"]) == original and bytes(row["sha256"]) == sha256(original).digest()
        assert row["status"] == "complete"
        assert _refresh(claim).json() == receipt.json()
        assert run_seed(verify=True) == seed and len(seed["orders"]) == 32
    finally:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.conversations WHERE id = "
                        "(SELECT conversation_id FROM public.order_triage_claims WHERE id = %s)", (claim[1],))
            cur.execute("DROP TABLE IF EXISTS public.claim_photo_matches, public.claim_photo_analyses")
