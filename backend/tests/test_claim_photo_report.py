"""Integration coverage for private staff reports and their additive schema."""

from contextlib import closing
from io import BytesIO
import json
import os
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import ExifTags, Image
import psycopg2
import pytest

from app import claim_photo_authenticity as authenticity, claim_photo_verification as fingerprint, claim_photo_vision as vision
from app.config import settings
from app.main import app
from scripts.rebuild_demo import DEFAULT_SCHEMA_PATH, main as rebuild_main, validate_demo_database_url
from scripts.seed_database import run_seed
from tests.test_claim_photo_verification import _image_data, _rows, _store
from tests.test_claim_photos import _auth, _completed_claim, _row, _upload, claims
from tests.test_demo_schema import _get_disposable_rebuild_dsn, require_test_owner

pytestmark = pytest.mark.requires_postgres


def _ticket(cur, claim, *, link="handoff", with_order=False):
    chat_id, session_id, order_id = _row(
        cur, """SELECT chat.id, chat.session_id, claim.order_id FROM public.order_triage_claims claim
                JOIN public.conversations chat ON chat.id = claim.conversation_id WHERE claim.id = %s""", (claim[1],),
    )
    ticket_id, = _row(cur, """INSERT INTO public.tickets (customer_id, order_id, subject, description)
                            VALUES (%s, %s, 'Photo evidence', 'Staff review') RETURNING id""",
                      (claim[0], order_id if with_order else None))
    if link == "handoff":
        cur.execute(
            """INSERT INTO public.pending_handoffs
               (customer_id, client_request_id, session_id, ticket_id, handoff_request_id, completed_at)
               VALUES (%s, %s, %s, %s, %s, clock_timestamp())""",
            (claim[0], str(uuid4()), session_id, ticket_id, str(uuid4())),
        )
    elif link == "conversation":
        cur.execute("UPDATE public.conversations SET ticket_id = %s WHERE id = %s", (ticket_id, chat_id))
    elif link == "escalation":
        cur.execute("INSERT INTO public.session_escalation_state (session_id, customer_id) VALUES (%s, %s)",
                    (session_id, claim[0]))
        cur.execute(
            """INSERT INTO public.escalation_events (session_id, customer_id, ticket_id, client_request_id, payload_hash)
               VALUES (%s, %s, %s, %s, 'fixture')""", (session_id, claim[0], ticket_id, str(uuid4())),
        )
    return ticket_id


def _receipt(dsn, claim, *images, link="handoff"):
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        key, *_ = _store(cur, claim, *images)
        receipt_id, = _row(cur, "SELECT receipt_id FROM public.claim_photo_objects WHERE object_key = %s", (key,))
        return _ticket(cur, claim, link=link), receipt_id


def _path(ticket, receipt):
    return f"/api/v1/tickets/{ticket}/photo-receipts/{receipt}/report"


def _staff_report(ticket, receipt, *, role="agent"):
    result = TestClient(app).get(_path(ticket, receipt), headers=_auth(1, role))
    assert result.status_code == 200, result.text
    assert result.headers["Cache-Control"] == "no-store"
    return result.json()


def _run_checks(dsn, *, product="supported", issue="supported", invoice="inconclusive",
                product_observation=None, issue_observation="Visible issue."):
    if product_observation is None:
        product_observation = ("Readable label names a different model." if product == "contradicted"
                               else "Readable label matches the selected product.")
    findings = {
        "product_model": {"status": product, "observation": product_observation,
                          "photo_positions": [1]},
        "reported_issue": {"status": issue, "observation": issue_observation, "photo_positions": [1]},
        "invoice_label": {"status": invoice, "observation": "Paper slip unavailable." if invoice == "inconclusive"
                          else "Readable order reference.", "photo_positions": [] if invoice == "inconclusive" else [1]},
    }
    assert fingerprint.run_batch(dsn).failed == 0
    assert vision.run_batch(dsn, SimpleNamespace(model_id="fake-vision", analyze=lambda *_: json.dumps(findings))).failed == 0
    assert authenticity.run_batch(dsn, authenticity.LocalMetadataDetector()).failed == 0


def _persisted(dsn, receipt):
    row, = _rows(dsn, "SELECT report, updated_at FROM public.claim_photo_reports WHERE receipt_id = %s", (receipt,))
    return row


def test_d07_accessory_outside_frame_needs_review_and_explains_follow_up(monkeypatch):
    dsn = _get_disposable_rebuild_dsn()
    if not dsn:
        pytest.skip("Set the disposable demo database opt-in for the seeded D07 report.")
    validate_demo_database_url(dsn)
    monkeypatch.setenv("DEMO_DATABASE_URL", dsn)
    monkeypatch.setattr(settings, "database_dsn", dsn)
    before, marker, _ = DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8").partition("-- BEGIN CLAIM PHOTO REPORT")
    assert marker
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        require_test_owner(conn, os.environ.get("DISPOSABLE_DEMO_RUN_ID"))
        cur.execute(before)
        assert _row(cur, "SELECT to_regclass('public.claim_photo_reports')") == (None,)
    seed = run_seed()
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        d07 = _completed_claim(cur, 7, issue="missing_contents", accessory="Ear tips")
        cur.execute(
            """UPDATE public.order_triage_claims claim
               SET selected_lines = jsonb_set(selected_lines, '{0,name}', to_jsonb(product.name))
               FROM public.order_items item JOIN public.products product ON product.id = item.product_id
               WHERE claim.id = %s AND item.id = (claim.selected_lines->0->>'line_id')::bigint""",
            (d07[1],),
        )
        ticket, = _row(cur, "SELECT id FROM public.tickets WHERE order_id = 7 AND customer_id = %s", (d07[0],))
        cur.execute(
            """UPDATE public.conversations SET ticket_id = %s
               WHERE id = (SELECT conversation_id FROM public.order_triage_claims WHERE id = %s)""",
            (ticket, d07[1]),
        )
    try:
        upload = _upload(d07, _image_data())
        assert upload.status_code == 200, upload.text
        receipt = upload.json()["receipt_id"]
        _run_checks(dsn, issue="inconclusive", issue_observation="The ear tips are outside the frame.",
                    product_observation="The label reads BassBuds TWS.")
        assert rebuild_main(["--add-claim-photo-report"]) == 0
        assert rebuild_main(["--add-claim-photo-report"]) == 0
        assert rebuild_main(["--add-claim-photo-routing"]) == 0
        report = _staff_report(ticket, receipt)
        assert report["verification_status"] == "NEEDS_REVIEW" and report["risk_score"] == 0
        assert report["checks_complete"] is True
        assert report["vision_findings"]["product_model"]["status"] == "supported"
        assert report["vision_findings"]["invoice_label"]["status"] == "inconclusive"
        assert report["authenticity_summary"] == (
            "The vision check supports the BassBuds TWS model. "
            "Establish whether the order was missing the claimed ear tips."
        )
        assert report["flags"] == [{
            "code": "issue_unconfirmed", "points": 0, "photo_positions": [1],
            "reason": "Establish whether the claimed accessory is missing (Ear tips).",
        }]
        assert _persisted(dsn, receipt)["report"] == report
        assert run_seed(verify=True) == seed
    finally:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.conversations WHERE id = "
                        "(SELECT conversation_id FROM public.order_triage_claims WHERE id = %s)", (d07[1],))
            cur.execute("DROP TABLE IF EXISTS public.claim_photo_routing_decisions, public.claim_photo_review_routes, "
                        "public.claim_photo_reports")


@pytest.mark.parametrize("invoice", ["supported", "inconclusive"])
def test_complete_supported_claim_is_verified_without_exif_or_required_slip(test_postgres_dsn, claims, invoice):
    dsn = test_postgres_dsn
    ticket, receipt = _receipt(dsn, claims[0], _image_data(), link="conversation")
    _run_checks(dsn, invoice=invoice)
    report = _staff_report(ticket, receipt)
    assert report["verification_status"] == "VERIFIED" and report["risk_score"] == 0
    assert report["photos"][0]["has_exif"] is False
    assert report["authenticity_summary"] == (
        "The completed vision check supports the selected product/model and the reported issue. "
        "Fingerprint and authenticity checks are complete."
    )
    assert report["source_versions"] == {
        "fingerprint": 1, "duplicate_matches": 1, "vision": {"version": 1, "model_id": "fake-vision", "status": "complete"},
        "authenticity": {"detector": "local_metadata", "version": "1"},
    }
    persisted = _persisted(dsn, receipt)
    assert _staff_report(ticket, receipt) == report
    assert _persisted(dsn, receipt) == persisted


def test_clear_product_conflict_is_flagged_even_with_incomplete_checks(test_postgres_dsn, claims):
    dsn = test_postgres_dsn
    ticket, receipt = _receipt(dsn, claims[0], _image_data())
    _run_checks(dsn, product="contradicted")
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("""DELETE FROM public.claim_photo_authenticity_checks check_result
                       USING public.claim_photo_objects photo
                       WHERE check_result.object_key = photo.object_key AND photo.receipt_id = %s""", (receipt,))
    report = _staff_report(ticket, receipt)
    assert report["verification_status"] == "FLAGGED" and report["risk_score"] == 60
    assert report["checks_complete"] is False
    conflict, = [flag for flag in report["flags"] if flag["points"]]
    assert (conflict["code"], conflict["photo_positions"]) == ("product_conflict", [1])
    assert "Check the label against the selected line." in report["authenticity_summary"]


def test_editor_tag_alone_stays_review_only(test_postgres_dsn, claims):
    dsn = test_postgres_dsn
    ticket, receipt = _receipt(dsn, claims[0], _image_data(png_software="Photoshop"))
    _run_checks(dsn)
    report = _staff_report(ticket, receipt)
    assert (report["verification_status"], report["risk_score"]) == ("NEEDS_REVIEW", 5)
    assert "possible editing signal" in report["authenticity_summary"]
    assert report["photos"][0]["authenticity_findings"]["digital_editing"]["status"] == "signal_observed"


def test_missing_and_retryable_checks_block_verified_until_configured_detector_finishes(test_postgres_dsn, claims, monkeypatch):
    dsn = test_postgres_dsn
    ticket, receipt = _receipt(dsn, claims[0], _image_data())
    missing = _staff_report(ticket, receipt)
    assert missing["verification_status"] == "NEEDS_REVIEW" and missing["risk_score"] == 0
    assert missing["photos"][0]["fingerprint_status"] == missing["source_versions"]["vision"]["status"] == "missing"
    _run_checks(dsn)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("""INSERT INTO public.claim_photo_authenticity_checks
                       (object_key, detector, detector_version, status)
                       SELECT object_key, 'configured-fake', 'v2', 'retryable' FROM public.claim_photo_objects
                       WHERE receipt_id = %s""", (receipt,))
    monkeypatch.setattr(settings, "claim_authenticity_provider", "external")
    monkeypatch.setattr(settings, "claim_authenticity_external_name", "configured-fake")
    monkeypatch.setattr(settings, "claim_authenticity_external_version", "v2")
    monkeypatch.setattr(settings, "claim_authenticity_external_url", "http://127.0.0.1:1")
    retryable = _staff_report(ticket, receipt)
    assert retryable["verification_status"] == "NEEDS_REVIEW" and not retryable["checks_complete"]
    assert retryable["authenticity_summary"] == "Complete the outstanding checks (authenticity detector)."
    assert retryable["photos"][0]["authenticity_status"] == "retryable"
    assert retryable["photos"][0]["authenticity_findings"] is None
    assert retryable["source_versions"]["authenticity"] == {"detector": "configured-fake", "version": "v2"}
    monkeypatch.setattr(settings, "claim_authenticity_provider", "local")
    assert _staff_report(ticket, receipt)["verification_status"] == "VERIFIED"


def test_later_cross_order_duplicate_rebuilds_old_report_without_disclosing_other_claim(test_postgres_dsn, claims):
    dsn = test_postgres_dsn
    original = _image_data()
    ticket, receipt = _receipt(dsn, claims[0], original)
    _run_checks(dsn)
    assert _staff_report(ticket, receipt)["verification_status"] == "VERIFIED"
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        order, = _row(cur, "SELECT order_id FROM public.order_triage_claims WHERE id = %s", (claims[0][1],))
        _store(cur, _completed_claim(cur, order), original)
    assert fingerprint.run_batch(dsn) == fingerprint.BatchResult(1, 0)
    same_order = _staff_report(ticket, receipt)
    assert (same_order["verification_status"], same_order["risk_score"]) == ("NEEDS_REVIEW", 10)
    assert "Check whether the overlap is explainable." in same_order["authenticity_summary"]
    first = _persisted(dsn, receipt)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        other_key, = _store(cur, claims[1], original)
    assert fingerprint.run_batch(dsn) == fingerprint.BatchResult(1, 0)
    report = _staff_report(ticket, receipt)
    assert (report["verification_status"], report["risk_score"]) == ("FLAGGED", 60)
    cross_order = [match for match in report["duplicate_matches"] if match["scope"] == "different_order"]
    assert cross_order == [{
        "position": 1, "kind": "exact_reuse", "scope": "different_order",
        "match_count": 1, "minimum_hamming_distance": 0,
    }]
    assert report["authenticity_summary"] == (
        "Photo 1 of this receipt matched exactly across orders. Check whether reuse is explainable."
    )
    assert other_key not in json.dumps(report) and claims[1][1] not in json.dumps(report)
    updated = _persisted(dsn, receipt)
    assert updated["updated_at"] > first["updated_at"] and updated["report"] == report
    assert _staff_report(ticket, receipt) == report and _persisted(dsn, receipt) == updated


def test_staff_access_and_wrong_ticket_including_same_customer_and_order(test_postgres_dsn, claims, monkeypatch):
    dsn = test_postgres_dsn
    linked_ticket, receipt = _receipt(dsn, claims[0], _image_data(), link="escalation")
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        order, = _row(cur, "SELECT order_id FROM public.order_triage_claims WHERE id = %s", (claims[0][1],))
        other_claim = _completed_claim(cur, order)
        wrong_ticket = _ticket(cur, other_claim, with_order=True)
    try:
        client = TestClient(app)
        assert client.get(_path(linked_ticket, receipt), headers=_auth(claims[0][0])).status_code == 401
        assert client.get(_path(linked_ticket, receipt)).status_code == 401
        assert client.get(_path(wrong_ticket, receipt), headers=_auth(1, "agent")).status_code == 404
        assert client.get(_path(linked_ticket, uuid4()), headers=_auth(1, "agent")).status_code == 404
        assert _rows(dsn, "SELECT receipt_id FROM public.claim_photo_reports WHERE receipt_id = %s", (receipt,)) == []
        assert client.get(_path(linked_ticket, receipt), headers=_auth(1, "admin")).status_code == 200
        monkeypatch.setattr(settings, "agent_secret", "test-staff-token")
        assert client.get(_path(linked_ticket, receipt), headers={"X-Agent-Token": "test-staff-token"}).status_code == 200
    finally:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.escalation_events WHERE ticket_id = %s", (linked_ticket,))
            cur.execute("DELETE FROM public.session_escalation_state WHERE customer_id = %s", (claims[0][0],))


def test_ticket_order_can_disambiguate_completed_claims_in_the_same_chat(test_postgres_dsn, claims):
    dsn = test_postgres_dsn
    ticket, receipt = _receipt(dsn, claims[0], _image_data())
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        order, = _row(cur, "SELECT order_id FROM public.order_triage_claims WHERE id = %s", (claims[0][1],))
        other_order, = _row(
            cur, """INSERT INTO public.orders (customer_id, product_id, status, order_date, shipped_at, delivered_at)
                    SELECT customer_id, product_id, status, order_date, shipped_at, delivered_at
                    FROM public.orders WHERE id = %s RETURNING id""",
            (order,),
        )
        cur.execute(
            """INSERT INTO public.order_triage_claims
                   (conversation_id, customer_id, order_id, order_status, revision, step, completed_at)
               SELECT conversation_id, customer_id, %s, order_status, 2, 'review', clock_timestamp()
               FROM public.order_triage_claims WHERE id = %s""",
            (other_order, claims[0][1]),
        )
    client = TestClient(app)
    headers = _auth(1, "agent")
    assert client.get(_path(ticket, receipt), headers=headers).status_code == 404
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE public.tickets SET order_id = %s WHERE id = %s", (other_order, ticket))
    assert client.get(_path(ticket, receipt), headers=headers).status_code == 404
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute("UPDATE public.tickets SET order_id = %s WHERE id = %s", (order, ticket))
    assert client.get(_path(ticket, receipt), headers=headers).status_code == 200


def test_staff_receipt_list_and_thumbnail_share_ticket_and_role_scope(test_postgres_dsn, claims):
    dsn = test_postgres_dsn
    metadata = Image.Exif()
    metadata[ExifTags.Base.ImageDescription] = "private description"
    with BytesIO() as buffer, Image.new("RGB", (960, 720), "blue") as image:
        image.save(buffer, "JPEG", exif=metadata)
        original = buffer.getvalue()
    ticket, receipt = _receipt(dsn, claims[0], original)
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        wrong_ticket = _ticket(cur, claims[1])
        earlier_receipt, = _row(
            cur, """INSERT INTO public.claim_photo_receipts
                           (claim_id, evidence_step, request_id, content_digest, attempt, photo_count, received_at)
                       SELECT claim_id, evidence_step, %s, content_digest, 2, 1, received_at - interval '1 minute'
                       FROM public.claim_photo_receipts WHERE id = %s RETURNING id""",
            (str(uuid4()), receipt),
        )
    client = TestClient(app)
    staff = _auth(1, "agent")
    customer = _auth(claims[0][0])
    list_path = f"/api/v1/tickets/{ticket}/photo-receipts"
    image_path = f"{list_path}/{receipt}/photos/1/thumbnail"
    wrong_path = f"/api/v1/tickets/{wrong_ticket}/photo-receipts"

    catalog = client.get(list_path, headers=staff)
    assert catalog.status_code == 200 and catalog.headers["Cache-Control"] == "private, no-store"
    listed = catalog.json()
    assert [item["receipt_id"] for item in listed] == [receipt, earlier_receipt]
    assert all(set(item) == {"receipt_id", "attempt", "photo_count", "received_at"} for item in listed)
    assert client.get(wrong_path, headers=staff).json() == []

    thumbnail = client.get(image_path, headers=staff)
    assert thumbnail.status_code == 200
    assert thumbnail.headers["content-type"] == "image/jpeg"
    assert thumbnail.headers["Cache-Control"] == "private, no-store"
    assert thumbnail.headers["X-Content-Type-Options"] == "nosniff"
    assert len(thumbnail.content) <= 192 * 1024 and thumbnail.content != original
    assert b"private description" not in thumbnail.content
    with Image.open(BytesIO(thumbnail.content)) as jpeg:
        assert jpeg.size == (480, 360) and not jpeg.getexif()
    for path in (list_path, image_path):
        assert client.get(path, headers=customer).status_code == 401
        assert client.get(path).status_code == 401
    for path in (_path(wrong_ticket, receipt), f"{wrong_path}/{receipt}/photos/1/thumbnail",
                 f"{list_path}/{receipt}/photos/2/thumbnail", f"{list_path}/{uuid4()}/photos/1/thumbnail"):
        assert client.get(path, headers=staff).status_code == 404
    assert client.get(f"{list_path}/{receipt}/photos/5/thumbnail", headers=staff).status_code == 422


def test_staff_session_ticket_lookup_uses_durable_link(test_postgres_dsn, claims):
    dsn = test_postgres_dsn
    ticket, _ = _receipt(dsn, claims[0], _image_data())
    session, = _rows(
        dsn, """SELECT chat.session_id FROM public.conversations chat
                JOIN public.order_triage_claims claim ON chat.id = claim.conversation_id
                WHERE claim.id = %s""", (claims[0][1],),
    )
    path = f"/api/v1/dashboard/sessions/{session['session_id']}/ticket"
    client = TestClient(app)
    assert client.get(path, headers=_auth(claims[0][0])).status_code == 401
    result = client.get(path, headers=_auth(1, "agent"))
    assert result.status_code == 200 and result.json() == {"ticket_id": ticket}
    assert result.headers["Cache-Control"] == "private, no-store"


def test_generation_score_is_staff_evidence_only(test_postgres_dsn, claims, monkeypatch):
    from app.claim_dinov3 import DinoV3Detector

    dsn = test_postgres_dsn
    ticket, receipt = _receipt(dsn, claims[0], _image_data())
    _run_checks(dsn)
    baseline = _staff_report(ticket, receipt)
    monkeypatch.setattr(settings, "claim_authenticity_provider", "dinov3")
    monkeypatch.setattr(DinoV3Detector, "__init__", lambda self, path: None)
    monkeypatch.setattr(DinoV3Detector, "predict", lambda self, jpeg: 0.99)
    detector = authenticity.configured_detector()
    assert authenticity.run_batch(dsn, detector) == authenticity.BatchResult(1, 0)
    assert authenticity.run_batch(dsn, detector) == authenticity.BatchResult(0, 0)
    report = _staff_report(ticket, receipt)
    assert report["photos"][0]["authenticity_findings"]["ai_generation"]["generation_score"] == 9.9
    for key in ("risk_score", "verification_status", "flags"):
        assert report[key] == baseline[key]
    assert _persisted(dsn, receipt)["report"] == report
