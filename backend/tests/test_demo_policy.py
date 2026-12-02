from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.rag import retriever
from scripts import ingest_knowledge
from scripts.generate_indian_dataset import POLICY, catalog, generate_full_dataset

KB = Path(__file__).resolve().parents[1] / "knowledge_base"


def doc(name):
    return (KB / (name + ".md")).read_text(encoding="utf-8")


def test_customer_policy_matches_machine_contract():
    assert f"less than {POLICY['address_edit_minutes_exclusive']} minutes" in doc("shipping_policy")
    assert "neither processing nor shipment" in doc("shipping_policy")
    assert f"{POLICY['photo_claim_hours_inclusive']} elapsed hours" in doc("claim_evidence_policy")
    assert "sufficient proof of purchase" in doc("claim_evidence_policy")
    windows = POLICY["return_days_inclusive"]
    assert windows["electronics"] == windows["audio_wearables"] == windows["appliances"]
    assert f"have {windows['electronics']} elapsed days" in doc("return_policy")
    assert f"Accessories have {windows['accessories']} elapsed days" in doc("return_policy")
    for method, (low, high) in POLICY["refund_business_days"].items():
        assert f"{method}: {low}–{high} business days" in doc("payment_methods")
    assert f"{POLICY['credit_calendar_months']} calendar months" in doc("payment_methods")
    warranty = POLICY["warranty_months"]
    assert warranty["laptop"] == warranty["appliances"]
    assert warranty["electronics"] == warranty["audio_wearables"]
    for phrase in (
        f"appliances carry {warranty['appliances']} months",
        f"audio/wearables carry {warranty['electronics']} months",
        f"Accessories carry {warranty['accessories']} months",
    ):
        assert phrase in doc("warranty_policy")
    rows = [line for line in doc("product_catalog").splitlines() if line.startswith("**")]
    assert len(rows) == 64
    for row, p in zip(rows, catalog(), strict=True):
        for fact in (
            p["sku"],
            p["name"],
            p["category"],
            f"{p['price']:,}",
            f"{p['warranty_months']} months",
            ", ".join(p["in_box_accessories"]) or "No separate accessories",
        ):
            assert fact in row


def test_demo_window_boundaries():
    clock = datetime(2026, 12, 2, 8, tzinfo=timezone.utc)
    orders = {o["id"]: o for o in generate_full_dataset(clock)["orders"]}

    def edit_allowed(order):
        return (
            order["status"] == "active"
            and order["processing_started_at"] is None
            and clock - order["order_date"]
            < timedelta(minutes=POLICY["address_edit_minutes_exclusive"])
        )

    assert [edit_allowed(orders[i]) for i in (1, 2, 3, 4, 5, 29)] == [
        True,
        True,
        False,
        False,
        False,
        False,
    ]
    claim_window = timedelta(hours=POLICY["photo_claim_hours_inclusive"])
    assert clock - orders[31]["delivered_at"] == claim_window
    assert clock - orders[11]["delivered_at"] > claim_window
    for oid, category, eligible in [
        (12, "audio_wearables", True),
        (13, "electronics", False),
        (32, "accessories", True),
        (21, "accessories", False),
    ]:
        window = timedelta(days=POLICY["return_days_inclusive"][category])
        assert (clock <= orders[oid]["delivered_at"] + window) == eligible
    # D12 is at day 14. Move the review clock forward to the exact return deadline.
    assert clock + timedelta(days=1) == orders[12]["delivered_at"] + timedelta(
        days=POLICY["return_days_inclusive"]["audio_wearables"]
    )


def test_manifest_ingestion_and_selected_namespace(monkeypatch, tmp_path):
    from app.config import settings
    import pytest

    docs = ["shipping_policy", "claim_evidence_policy", "return_policy"]
    for name in docs:
        (tmp_path / (name + ".md")).write_text(doc(name), encoding="utf-8")
    monkeypatch.setattr(settings, "knowledge_base_dir", str(tmp_path))
    client = MagicMock()
    index = client.Index.return_value
    embeddings = lambda **kw: [SimpleNamespace(values=[1.0]) for _ in kw["inputs"]]
    client.inference.embed.side_effect = embeddings
    stored = {}

    def upsert(*, vectors, namespace):
        stored.update(
            {(namespace, v["id"]): SimpleNamespace(metadata=v["metadata"]) for v in vectors}
        )

    def fetch(*, ids, namespace):
        return SimpleNamespace(vectors={i: stored[(namespace, i)] for i in ids})

    index.upsert.side_effect = upsert
    index.fetch.side_effect = fetch
    monkeypatch.setattr(ingest_knowledge, "Pinecone", lambda **kwargs: client)
    namespace = ingest_knowledge.ingest(dry_run=True)
    assert not stored
    assert ingest_knowledge.ingest() == namespace
    monkeypatch.setattr(settings, "pinecone_namespace", namespace)
    monkeypatch.setattr(retriever, "_get_index", lambda: (client, index))
    for query, name in zip(
        ["Address edit at one hour", "Missing invoice", "Accessory return on day 30"],
        docs,
        strict=True,
    ):
        meta = stored[(namespace, name + ".md__chunk_000")].metadata
        index.query.return_value = SimpleNamespace(
            matches=[SimpleNamespace(metadata=meta, score=0.9)]
        )
        assert retriever.retrieve(query)[0]["source"] == name + ".md"
        assert index.query.call_args.kwargs["namespace"] == namespace
    (tmp_path / "shipping_policy.md").write_text("Shorter shipping policy.", encoding="utf-8")
    assert ingest_knowledge.ingest(dry_run=True) != namespace
    index.fetch.side_effect = lambda **kw: SimpleNamespace(vectors={})
    monkeypatch.setattr(ingest_knowledge.time, "sleep", lambda _: None)
    with pytest.raises(RuntimeError, match="Incomplete knowledge namespace"):
        ingest_knowledge.ingest()
