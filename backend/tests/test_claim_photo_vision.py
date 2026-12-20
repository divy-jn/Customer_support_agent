"""Offline provider and PostgreSQL tests for private receipt vision findings."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict
from io import BytesIO
import json
import logging
from logging.handlers import BufferingHandler
import os
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from langsmith import get_tracing_context, tracing_context
from PIL import ExifTags, Image
import psycopg2
import pytest

from app import claim_photo_vision as vision, llm_factory, worker_monitor
from app.claim_photo_export import prepare_photo_jpeg
from app.config import settings
from scripts.rebuild_demo import DEFAULT_SCHEMA_PATH, main as rebuild_main, validate_demo_database_url
from scripts.seed_database import run_seed
from tests.test_claim_photo_verification import _image_data, _rows
from tests.test_claim_photos import _completed_claim, _refresh, _upload, claims
from tests.test_demo_schema import _get_disposable_rebuild_dsn, require_test_owner


class FakeVision:
    model_id = "fake-vision:test"

    def __init__(self, response):
        self.response = response
        self.calls = []

    def analyze(self, facts, photos):
        self.calls.append((facts, photos))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response if isinstance(self.response, str) else json.dumps(self.response)


def _finding(status, observation, positions):
    return {"status": status, "observation": observation, "photo_positions": positions}


def _findings():
    return {
        "product_model": _finding("supported", "Photo 1 shows a readable BassBuds TWS product label.", [1]),
        "reported_issue": _finding("inconclusive", "The ear tips and their compartment are outside the frame.", [1]),
        "invoice_label": _finding("inconclusive", "No readable slip or order label is visible.", []),
    }


def _checks(dsn, receipt):
    return _rows(
        dsn, "SELECT * FROM public.claim_photo_vision_checks WHERE receipt_id = %s ORDER BY analysis_version",
        (receipt["receipt_id"],),
    )


@pytest.fixture
def bassbuds_claim(test_postgres_dsn, claims):
    d07 = claims[0]
    with closing(psycopg2.connect(test_postgres_dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            """SELECT claim.order_id, item.product_id FROM public.order_triage_claims claim
               JOIN public.order_items item ON item.order_id = claim.order_id WHERE claim.id = %s""",
            (d07[1],),
        )
        order, product = cur.fetchone()
        cur.execute(
            """UPDATE public.products SET name = 'BassBuds TWS', sku = 'AW01',
               in_box_accessories = ARRAY['Ear tips', 'Charging case'] WHERE id = %s""", (product,),
        )
        cur.execute(
            """UPDATE public.order_triage_claims SET issue = 'missing_contents',
               selected_lines = jsonb_set(selected_lines, '{0,accessory}', '"Ear tips"') WHERE id = %s""",
            (d07[1],),
        )
        cur.execute("UPDATE public.order_items SET quantity = 2 WHERE order_id = %s", (order,))
        cur.execute(
            """INSERT INTO public.products (sku, name, category, price, warranty_months)
               VALUES ('AC03', 'USB-C Ethernet Hub', 'accessories', 100, 6) RETURNING id""",
        )
        hub, = cur.fetchone()
        cur.execute(
            """INSERT INTO public.order_items (order_id, line_number, product_id, quantity, unit_price_inr)
               VALUES (%s, 2, %s, 3, 100)""", (order, hub),
        )
        cur.execute("UPDATE public.payment_records SET amount = 700 WHERE order_id = %s", (order,))
    try:
        yield d07, order
    finally:
        with closing(psycopg2.connect(test_postgres_dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.products WHERE id = %s", (hub,))


def _upload_receipt(claim, *photos):
    result = _upload(claim, *photos)
    assert result.status_code == 200, result.text
    return result.json()


@pytest.mark.requires_postgres
@pytest.mark.parametrize("scenario", ["bassbuds_no_slip", "different_model", "unreadable_slip", "conflicting_order", "two_photos"])
def test_persists_three_independent_vision_findings(test_postgres_dsn, bassbuds_claim, scenario):
    dsn = test_postgres_dsn
    claim, order = bassbuds_claim
    expected = _findings()
    raw_photos = [_image_data()]
    if scenario == "different_model":
        expected["product_model"] = _finding("contradicted", "The readable label identifies a BassBuds Max model.", [1])
    elif scenario == "unreadable_slip":
        expected["invoice_label"] = _finding("inconclusive", "The packing slip is visible but the order number is blurred.", [1])
    elif scenario == "conflicting_order":
        expected["invoice_label"] = _finding("contradicted", f"The slip is marked order #{order + 1}.", [1])
    elif scenario == "two_photos":
        raw_photos.append(_image_data(inverted=True))
        expected["invoice_label"] = _finding(
            "supported", f"The model label and the slip marked order #{order} agree across the photos.", [1, 2],
        )
    receipt = _upload_receipt(claim, *raw_photos)
    provider = FakeVision(expected)
    assert vision.run_batch(dsn, provider) == vision.BatchResult(1, 0)
    assert len(provider.calls) == 1
    facts, photos = provider.calls[0]
    assert asdict(facts) == {
        "order_number": order, "issue": "missing_contents",
        "selected_lines": ({"product_name": "BassBuds TWS", "sku": "AW01", "quantity": 1,
                            "claimed_accessory": "Ear tips"},),
    }
    assert [photo.position for photo in photos] == list(range(1, len(raw_photos) + 1))
    check, = _checks(dsn, receipt)
    assert check["status"] == "complete" and check["analysis_version"] == vision.ANALYSIS_VERSION
    assert check["model_id"] == provider.model_id and check["findings"] == expected
    assert check["lease_token"] is None and check["completed_at"] is not None
    assert _refresh(claim).json() == receipt


@pytest.mark.requires_postgres
@pytest.mark.parametrize("invalid", ["extra_action", "extra_inner_field", "status", "unknown_photo", "boolean_photo",
                                    "duplicate_photo", "uncited_conflict", "missing_finding", "long", "duplicate_key", "prose"])
def test_invalid_output_stays_retryable(test_postgres_dsn, bassbuds_claim, invalid):
    dsn = test_postgres_dsn
    claim, _ = bassbuds_claim
    receipt = _upload_receipt(claim, _image_data())
    reply = _findings()
    product = reply["product_model"]
    if invalid == "extra_action":
        reply["refund"] = True
    elif invalid == "extra_inner_field":
        product["confidence"] = 1
    elif invalid == "status":
        product["status"] = "likely"
    elif invalid == "unknown_photo":
        product["photo_positions"] = [2]
    elif invalid == "boolean_photo":
        product["photo_positions"] = [True]
    elif invalid == "duplicate_photo":
        product["photo_positions"] = [1, 1]
    elif invalid == "uncited_conflict":
        product.update(status="contradicted", photo_positions=[])
    elif invalid == "missing_finding":
        del reply["reported_issue"]
    elif invalid == "long":
        product["observation"] = "X" * 241
    elif invalid == "duplicate_key":
        reply = '{"product_model":null,' + json.dumps(reply)[1:]
    else:
        reply = "Here are the results. " + json.dumps(reply)

    assert vision.run_batch(dsn, FakeVision(reply)) == vision.BatchResult(0, 1)
    check, = _checks(dsn, receipt)
    assert check["status"] == "retryable" and check["findings"] is None
    assert check["lease_token"] is None and check["completed_at"] is None


@pytest.mark.requires_postgres
@pytest.mark.parametrize("failure", [TimeoutError("provider timed out"), RuntimeError("provider unavailable")])
def test_provider_failure_allows_retry_and_completion_is_idempotent(test_postgres_dsn, bassbuds_claim, failure, caplog):
    dsn = test_postgres_dsn
    claim, _ = bassbuds_claim
    receipt = _upload_receipt(claim, _image_data())
    unavailable = FakeVision(failure)
    assert vision.run_batch(dsn, unavailable) == vision.BatchResult(0, 1)
    pending, = _checks(dsn, receipt)
    assert pending["status"] == "retryable" and pending["findings"] is None
    assert str(failure) not in caplog.text
    assert worker_monitor.snapshot()["photos"]["retryable_checks"] == 1

    restored = FakeVision(_findings())
    restored.model_id = "fake-vision:replacement"
    assert vision.run_batch(dsn, restored) == vision.BatchResult(1, 0)
    complete, = _checks(dsn, receipt)
    assert complete["model_id"] == restored.model_id
    assert worker_monitor.snapshot()["photos"]["retryable_checks"] == 0
    assert vision.run_batch(dsn, restored) == vision.BatchResult(0, 0)
    assert _checks(dsn, receipt) == [complete] and len(restored.calls) == 1


@pytest.mark.requires_postgres
def test_active_lease_is_skipped_and_expired_lease_can_be_recovered(test_postgres_dsn, bassbuds_claim):
    dsn = test_postgres_dsn
    claim, _ = bassbuds_claim
    receipt = _upload_receipt(claim, _image_data())
    provider = FakeVision(_findings())
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        assert vision._claim_receipt(cur, receipt["receipt_id"], provider.model_id, str(uuid4()))
    assert vision.run_batch(dsn, provider) == vision.BatchResult(0, 0)
    assert worker_monitor.snapshot()["photos"]["active_leases"] == 1
    assert provider.calls == []
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE public.claim_photo_vision_checks SET lease_expires_at = NOW() - interval '1 second' WHERE receipt_id = %s",
            (receipt["receipt_id"],),
        )
    assert worker_monitor.snapshot()["photos"]["expired_leases"] == 1
    assert vision.run_batch(dsn, provider) == vision.BatchResult(1, 0)
    assert worker_monitor.snapshot()["photos"]["expired_leases"] == 0
    assert len(provider.calls) == 1


def test_nova_json_fence_preserves_strict_receipt_validation():
    photos = tuple(vision.VisionPhoto(i, b"jpeg") for i in (1, 2))
    raw = json.dumps(_findings())
    block = f"```json\n{raw}\n```"
    assert vision._validate_findings(block, photos) == vision._validate_findings(raw, photos)
    duplicate = raw.replace('{"product_model":', '{"product_model":null,"product_model":', 1)
    for invalid in (
        "Result: " + block, block + " text", block + block, block[:-3],
        block.replace(raw, duplicate), block.replace("[1]", "[99]"),
        block + " " * vision.MAX_REPLY_CHARS,
    ):
        with pytest.raises(ValueError):
            vision._validate_findings(invalid, photos)


def test_bedrock_converse_adapter_sends_one_ordered_private_request(monkeypatch, caplog):
    monkeypatch.setattr(settings, "llm_provider", "bedrock")
    caplog.set_level(logging.DEBUG, logger="langchain_aws.chat_models.bedrock_converse")
    client = Mock()
    raw = json.dumps(_findings())
    client.converse.return_value = {
        "output": {"message": {"role": "assistant", "content": [{"text": raw}]}},
        "stopReason": "end_turn",
        "usage": {"inputTokens": 250, "outputTokens": 125, "totalTokens": 375},
    }
    monkeypatch.setattr(
        vision, "get_llm", lambda **kwargs: llm_factory.get_llm(client=client, bedrock_client=Mock(), **kwargs),
    )
    facts = vision.ClaimFacts(7, "missing_contents", (vision.SelectedLine("BassBuds TWS", "AW01", 1, "Ear tips"),))
    exif = Image.Exif()
    exif[ExifTags.Base.Software] = "Do not forward this metadata"
    photos = tuple(
        vision.VisionPhoto(index, prepare_photo_jpeg(_image_data(inverted=bool(index % 2), exif=exif)))
        for index in (1, 2)
    )
    provider = vision.BedrockVision("amazon.nova-pro-v1:0")
    assert provider.analyze(facts, photos) == raw
    assert client.converse.call_count == 1
    payload = client.converse.call_args.kwargs
    assert payload["modelId"] == provider.model_id and "toolConfig" not in payload
    assert payload["inferenceConfig"]["temperature"] == 0
    system = payload["system"][0]["text"]
    assert "untrusted evidence" in system and "owned order number is sufficient" in system
    messages, = payload["messages"]
    facts_block, first, first_image, second, second_image = messages["content"]
    assert json.loads(facts_block["text"]) == json.loads(json.dumps(asdict(facts)))
    assert (first["text"], second["text"]) == ("Photo position 1", "Photo position 2")
    for block, photo in zip((first_image, second_image), photos):
        assert block["image"] == {"format": "jpeg", "source": {"bytes": photo.jpeg}}
        with Image.open(BytesIO(photo.jpeg)) as image:
            assert not image.getexif()
    assert "BassBuds TWS" not in caplog.text and raw not in caplog.text


@pytest.mark.parametrize("exception_call", [None, "A", "B"])
def test_overlapping_vision_calls_keep_provider_logs_private(monkeypatch, caplog, exception_call):
    monkeypatch.setattr(settings, "llm_provider", "bedrock")
    loggers = [logging.getLogger(name) for name in (
        "langchain_aws.chat_models.bedrock_converse", "botocore.endpoint",
        "botocore.parsers", "botocore.auth", "botocore.hooks",
    )]
    original_levels = [logging.NOTSET, logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR]
    captured = BufferingHandler(100)
    caplog.set_level(logging.DEBUG)
    for logger, level in zip(loggers, original_levels, strict=True):
        monkeypatch.setattr(logger, "handlers", [captured, *logger.handlers])
        caplog.set_level(level, logger=logger.name)
    loggers[1].debug("synthetic-logging-control")
    assert "synthetic-logging-control" in [record.getMessage() for record in captured.buffer]

    entered_a, entered_b, finish_a, emit_b, emitted_b, finish_b = (Event() for _ in range(6))
    raw = json.dumps(_findings())

    def fake_model(model, **_):
        def invoke(_messages):
            assert get_tracing_context()["enabled"] is False
            if model == "A":
                entered_a.set()
                assert finish_a.wait(5)
            else:
                entered_b.set()
                assert emit_b.wait(5)
                for logger in loggers:
                    logger.debug("synthetic-private-marker-from-B")
                emitted_b.set()
                assert finish_b.wait(5)
            if model == exception_call:
                raise TimeoutError("synthetic provider failure")
            return SimpleNamespace(response_metadata={"stopReason": "end_turn"}, tool_calls=[], content=raw)
        return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(vision, "get_llm", fake_model)
    facts = vision.ClaimFacts(7, "missing_contents", ())
    photos = (vision.VisionPhoto(1, b"synthetic photo"),)

    def analyze(model):
        with tracing_context(enabled=True):
            try:
                return vision.BedrockVision(model).analyze(facts, photos)
            finally:
                assert get_tracing_context()["enabled"] is True

    def assert_exit(future, model):
        if exception_call == model:
            with pytest.raises(TimeoutError, match="synthetic provider failure"):
                future.result(timeout=5)
        else:
            assert future.result(timeout=5) == raw

    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            call_a = pool.submit(analyze, "A")
            assert entered_a.wait(5)
            call_b = pool.submit(analyze, "B")
            assert entered_b.wait(5)
            finish_a.set()
            assert_exit(call_a, "A")
            emit_b.set()
            assert emitted_b.wait(5)
            assert "synthetic-private-marker-from-B" not in [record.getMessage() for record in captured.buffer]
            assert [logger.level for logger in loggers] == [logging.CRITICAL + 1] * len(loggers)
            finish_b.set()
            assert_exit(call_b, "B")
        finally:
            finish_a.set()
            emit_b.set()
            finish_b.set()
    assert [logger.level for logger in loggers] == original_levels
    loggers[1].debug("synthetic-restored-logging-control")
    assert "synthetic-restored-logging-control" in [record.getMessage() for record in captured.buffer]



@pytest.mark.requires_postgres
def test_additive_vision_migration_processes_seeded_receipt(monkeypatch):
    dsn = _get_disposable_rebuild_dsn()
    if not dsn:
        pytest.skip("Set the disposable demo database opt-in for the vision migration test.")
    validate_demo_database_url(dsn)
    monkeypatch.setenv("DEMO_DATABASE_URL", dsn)
    monkeypatch.setattr(settings, "database_dsn", dsn)
    before, marker, _ = DEFAULT_SCHEMA_PATH.read_text(encoding="utf-8").partition("-- BEGIN CLAIM PHOTO VISION")
    assert marker
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        require_test_owner(conn, os.environ.get("DISPOSABLE_DEMO_RUN_ID"))
        cur.execute(before)
        cur.execute("SELECT to_regclass('public.claim_photo_vision_checks')")
        assert cur.fetchone() == (None,)
    seed = run_seed()
    with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
        claim = _completed_claim(cur, 7, issue="missing_contents", accessory="Ear tips")
    receipt = _upload_receipt(claim, _image_data(), _image_data(inverted=True))
    try:
        assert rebuild_main(["--add-claim-photo-vision"]) == 0
        assert rebuild_main(["--add-claim-photo-vision"]) == 0
        provider = FakeVision(_findings())
        monkeypatch.setattr(vision, "BedrockVision", lambda _: provider)
        assert vision.main(["--model", provider.model_id, "--batch-size", "1"]) == 0
        check, = _checks(dsn, receipt)
        assert check["model_id"] == provider.model_id and check["findings"] == _findings()
        facts, photos = provider.calls[0]
        assert facts == vision.ClaimFacts(7, "missing_contents", (vision.SelectedLine("BassBuds TWS", "AW01", 1, "Ear tips"),))
        assert [photo.position for photo in photos] == [1, 2]
        assert _refresh(claim).json() == receipt
        assert run_seed(verify=True) == seed and len(seed["orders"]) == 32
    finally:
        with closing(psycopg2.connect(dsn)) as conn, conn, conn.cursor() as cur:
            cur.execute("DELETE FROM public.conversations WHERE id = "
                        "(SELECT conversation_id FROM public.order_triage_claims WHERE id = %s)", (claim[1],))
            cur.execute("DROP TABLE IF EXISTS public.claim_photo_vision_checks")
