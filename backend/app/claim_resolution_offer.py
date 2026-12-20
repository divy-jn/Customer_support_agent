"""Quote and record customer-owned claim resolutions against the payment ledger."""

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256
from hmac import compare_digest
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import JSONResponse
from psycopg2.extras import Json
from pydantic import BaseModel, ConfigDict, Field

from app.agents.approval_service import sign_approval_payload
from app.claim_assessment import _next_step
from app.claim_photo_authenticity import configured_detector_identity
from app.claim_photo_report import (
    CURRENT_ROUTING_DECISION,
    REPORT_INPUTS_DIGEST,
    REPORT_INPUTS_JOIN,
    report_input_parameters,
)
from app.claim_photos import CustomerId, EVIDENCE_STEP, RequestId, _claim_facts, _transaction
from app.claim_refund_reconciliation import QUEUED_MESSAGE
from app.support_policy import SUPPORT_POLICY

router = APIRouter()
UNAVAILABLE = "Resolution offers are temporarily unavailable."
OPERATION = "confirm_claim_resolution"
PRIVATE_RESPONSE = {"Cache-Control": "private, no-store"}


class AffectedItem(BaseModel):
    line_id: int
    name: str
    quantity: int
    unit_price_inr: Decimal


class SourceRefund(BaseModel):
    type: Literal["original_payment_method"] = "original_payment_method"
    amount_inr: Decimal
    payment_method: str
    estimated_business_days: tuple[int, int]
    timing_from: Literal["approval"] = "approval"


class StoreCredit(BaseModel):
    type: Literal["optional_store_credit"] = "optional_store_credit"
    amount_inr: Decimal
    valid_calendar_months: int = Field(gt=0)
    validity_from: Literal["issuance"] = "issuance"


class RefundOption(SourceRefund):
    confirmation_reference: str


class CreditOption(StoreCredit):
    confirmation_reference: str


class ResolutionTerms(BaseModel):
    claim_id: UUID
    receipt_id: UUID
    policy_version: str
    currency: Literal["INR"] = "INR"
    items: list[AffectedItem]
    amount_inr: Decimal


class ResolutionOffer(ResolutionTerms):
    status: Literal["offer_available"] = "offer_available"
    options: list[RefundOption | CreditOption]
    confirmation_required: bool = SUPPORT_POLICY["resolution_requires_customer_confirmation"]
    message: str = "This is a resolution offer. Your confirmation is required before it can proceed."


class ResolutionNextStep(BaseModel):
    status: Literal["awaiting_verification", "review_required", "no_offer"]
    claim_id: UUID
    policy_version: str
    next_step: Literal["await_photo_review", "specialist_review", "return_review", "warranty_review"]
    message: str


class ResolutionAcceptance(ResolutionTerms):
    status: Literal["choice_recorded"] = "choice_recorded"
    acceptance_id: UUID
    accepted_at: datetime
    option: SourceRefund | StoreCredit
    message: str


class ConfirmResolution(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_reference: str = Field(min_length=132, max_length=132, pattern=r"^v1\.[0-9a-f]{64}\.[0-9a-f]{64}$")


class OfferChanged(BaseModel):
    status: Literal["offer_changed"] = "offer_changed"
    message: str = "The resolution offer has changed. Review the current options before confirming."
    offer: ResolutionOffer


class OfferAlreadyAccepted(BaseModel):
    status: Literal["offer_already_accepted"] = "offer_already_accepted"
    acceptance: ResolutionAcceptance


@dataclass
class Quote:
    order_id: int
    payment_reference: str
    payment_method: str
    items: list[AffectedItem]
    line_amounts: dict[int, Decimal]


@dataclass
class QuotedOffer:
    offer: ResolutionOffer
    quote: Quote


def _digest(payload: dict) -> str:
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _reference(customer_id: int, claim_id: UUID, digest: str) -> str:
    payload = json.dumps([OPERATION, "v1", customer_id, str(claim_id), digest], separators=(",", ":"))
    try:
        signature = sign_approval_payload(payload)
    except RuntimeError as exc:
        raise HTTPException(503, UNAVAILABLE) from exc
    return f"v1.{digest}.{signature}"


def _current_decision(cur, claim_id: UUID, customer_id: int) -> tuple[str, str | None, str] | None:
    try:
        detector = configured_detector_identity()
    except ValueError as exc:
        raise HTTPException(503, UNAVAILABLE) from exc
    cur.execute(
        f"""SELECT receipt.id, {CURRENT_ROUTING_DECISION}, encode({REPORT_INPUTS_DIGEST}, 'hex')
            FROM public.order_triage_claims claim
            CROSS JOIN LATERAL (
                SELECT id, photo_count FROM public.claim_photo_receipts
                WHERE claim_id = claim.id AND evidence_step = %(step)s
                ORDER BY attempt DESC LIMIT 1
            ) receipt
            {REPORT_INPUTS_JOIN}
            WHERE claim.id = %(claim)s AND claim.customer_id = %(owner)s""",
        {**report_input_parameters(detector), "step": EVIDENCE_STEP, "claim": str(claim_id), "owner": customer_id},
    )
    return cur.fetchone()


def _quote(cur, claim_id: UUID, customer_id: int, lines: list[dict]) -> Quote | None:
    cur.execute(
        """SELECT payment.order_id, payment.amount, payment.payment_method, payment.transaction_reference,
                  payment.compensation_history_complete, item.id, product.name, item.quantity, item.unit_price_inr
           FROM public.order_triage_claims claim
           JOIN public.payment_records payment
             ON payment.order_id = claim.order_id AND payment.customer_id = claim.customer_id
           JOIN public.order_items item ON item.order_id = payment.order_id
           JOIN public.products product ON product.id = item.product_id
           WHERE claim.id = %s AND claim.customer_id = %s""",
        (str(claim_id), customer_id),
    )
    basket = cur.fetchall()
    if not basket:
        return None
    order_id, captured, method, payment_reference, history_complete, *_ = basket[0]
    if not history_complete:
        return None

    purchased = {line_id: (name, quantity, price) for _, _, _, _, _, line_id, name, quantity, price in basket}
    cur.execute(
        """SELECT event.state, event.amount_inr,
                  array_agg(allocation.order_item_id ORDER BY allocation.order_item_id),
                  array_agg(allocation.amount_inr ORDER BY allocation.order_item_id)
           FROM public.payment_compensation_records event
           LEFT JOIN public.payment_compensation_allocations allocation
             ON allocation.compensation_reference = event.compensation_reference
             AND allocation.order_id = event.order_id
           WHERE event.order_id = %s AND event.state IN ('settled', 'pending')
           GROUP BY event.compensation_reference
           UNION ALL
           SELECT 'accepted', accepted.amount_inr,
                  array_agg(part.key::bigint ORDER BY part.key), array_agg(part.value::numeric ORDER BY part.key)
           FROM public.claim_resolution_acceptances accepted
           CROSS JOIN LATERAL jsonb_each_text(accepted.line_amounts) part
           WHERE accepted.order_id = %s AND accepted.issued_credit_reference IS NULL
             AND accepted.simulated_refund_reference IS NULL
           GROUP BY accepted.claim_id""",
        (order_id, order_id),
    )
    paid_by_line: dict[int, Decimal] = {}
    remaining_capture = captured
    for state, amount, line_ids, allocations in cur.fetchall():
        if state == "pending" or None in allocations or sum(allocations) != amount:
            return None
        remaining_capture -= amount
        for line_id, allocated in zip(line_ids, allocations, strict=True):
            paid_by_line[line_id] = paid_by_line.get(line_id, Decimal("0.00")) + allocated

    if remaining_capture < 0 or any(
        line_id not in purchased or paid > purchased[line_id][1] * purchased[line_id][2]
        for line_id, paid in paid_by_line.items()
    ):
        return None

    items, line_amounts = [], {}
    for line in lines:
        line_id = line["line_id"]
        quantity = line["quantity"]
        if line_id not in purchased:
            return None
        name, purchased_quantity, unit_price = purchased[line_id]
        if purchased_quantity != line["purchased_quantity"] or unit_price != Decimal(line["unit_price_inr"]):
            return None
        prior = paid_by_line.get(line_id, Decimal("0.00"))
        remaining_line = purchased_quantity * unit_price - prior
        # A line allocation cannot identify which units received partial compensation.
        if prior and remaining_line and quantity != purchased_quantity:
            return None
        line_amount = min(quantity * unit_price, remaining_line, remaining_capture)
        if line_amount > 0:
            line_amounts[line_id] = line_amount
            remaining_capture -= line_amount
        items.append(AffectedItem(line_id=line_id, name=name, quantity=quantity, unit_price_inr=unit_price))

    return Quote(order_id, payment_reference, method, items, line_amounts)


def _current_offer(cur, claim_id: UUID, customer_id: int, facts: dict) -> QuotedOffer | ResolutionNextStep:
    policy_version = SUPPORT_POLICY["version"]

    def review(message: str, *, next_step="specialist_review") -> ResolutionNextStep:
        return ResolutionNextStep(
            status="review_required", claim_id=claim_id, policy_version=policy_version,
            next_step=next_step, message=message,
        )

    next_step, message = _next_step(facts, datetime.now(timezone.utc))
    if next_step != EVIDENCE_STEP:
        return review(message, next_step=next_step)

    decision = _current_decision(cur, claim_id, customer_id)
    if decision is None or decision[1] is None:
        return ResolutionNextStep(
            status="awaiting_verification", claim_id=claim_id, policy_version=policy_version, next_step="await_photo_review",
            message="Check the latest photo submission in Order help before reviewing resolution options.",
        )
    receipt_id, verification_status, evidence_digest = decision
    if verification_status != "VERIFIED":
        return review("A specialist needs to review the photos and confirm which resolution options apply.")

    lines = facts["lines"]
    if any(line["accessory"] is not None for line in lines):
        return review("Ask a specialist to check the missing accessory and the available resolution options.")
    if facts["issue"] not in SUPPORT_POLICY["automatic_monetary_offer_claim_types"]:
        return review("Ask a specialist to assess the affected items and confirm the available resolution options.")
    if len({line["line_id"] for line in lines}) != len(lines):
        return review("A specialist needs to verify the affected items and quantities.")

    quote = _quote(cur, claim_id, customer_id, lines)
    if quote is None:
        return review("A specialist needs to verify any prior refunds or credits and the remaining amount.")
    amount = sum(quote.line_amounts.values(), Decimal("0.00"))
    if amount == 0:
        return ResolutionNextStep(
            status="no_offer", claim_id=claim_id, policy_version=policy_version, next_step="specialist_review",
            message="There is no remaining compensation for the affected items. Contact support if you have questions.",
        )

    terms = ResolutionTerms(
        claim_id=claim_id, receipt_id=receipt_id, policy_version=policy_version, items=quote.items, amount_inr=amount,
    )
    binding = {
        **terms.model_dump(mode="json"), "order_id": quote.order_id, "payment_reference": quote.payment_reference,
        "issue": facts["issue"], "evidence_digest": evidence_digest,
        "line_amounts": {line_id: str(value) for line_id, value in quote.line_amounts.items()},
    }
    options: list[RefundOption | CreditOption] = []
    destinations = SUPPORT_POLICY["refund_destinations"]
    timing = SUPPORT_POLICY["refund_business_days"].get(quote.payment_method)
    if timing is None:
        return review("Ask a payment specialist to check the recorded payment method and resolution options.")
    if "original_payment_method" in destinations:
        refund = SourceRefund(amount_inr=amount, payment_method=quote.payment_method, estimated_business_days=tuple(timing))
        reference = _reference(customer_id, claim_id, _digest({**binding, "option": refund.model_dump(mode="json")}))
        options.append(RefundOption(**refund.model_dump(), confirmation_reference=reference))
    if "optional_store_credit" in destinations:
        credit = StoreCredit(amount_inr=amount, valid_calendar_months=SUPPORT_POLICY["credit_calendar_months"])
        reference = _reference(customer_id, claim_id, _digest({**binding, "option": credit.model_dump(mode="json")}))
        options.append(CreditOption(**credit.model_dump(), confirmation_reference=reference))
    if not options:
        return review("Ask a payment specialist to check the available resolution options for this order.")

    return QuotedOffer(ResolutionOffer(**terms.model_dump(), options=options), quote)


def _recorded_choice(cur, claim_id: str) -> ResolutionAcceptance | None:
    cur.execute("SELECT acceptance FROM public.claim_resolution_acceptances WHERE claim_id = %s", (claim_id,))
    row = cur.fetchone()
    return ResolutionAcceptance.model_validate(row[0]) if row else None


def _customer_choice(cur, recorded: ResolutionAcceptance) -> ResolutionAcceptance:
    if not isinstance(recorded.option, SourceRefund):
        return recorded
    cur.execute(
        """SELECT ticket.status, accepted.simulated_refund_at FROM public.claim_resolution_acceptances accepted
           JOIN public.tickets ticket ON ticket.id = accepted.refund_reconciliation_ticket_id
           WHERE accepted.claim_id = %s""",
        (str(recorded.claim_id),),
    )
    row = cur.fetchone()
    if row is None:
        return recorded
    if row[1] is not None:
        return recorded.model_copy(update={"message": "Demo refund settled. No real money moved."})
    message = (
        "Your refund request was queued for specialist review."
        if row[0] in {"closed", "closed_inactivity"} else QUEUED_MESSAGE
    )
    return recorded.model_copy(update={"message": message})


@router.get("/claims/{claim_id}/resolution-offer")
def get_resolution_offer(
    claim_id: UUID, response: Response, customer_id: CustomerId,
) -> ResolutionOffer | ResolutionNextStep | ResolutionAcceptance:
    response.headers.update(PRIVATE_RESPONSE)
    with _transaction(readonly=True, unavailable=UNAVAILABLE) as cur:
        facts = _claim_facts(cur, customer_id, str(claim_id))
        if recorded := _recorded_choice(cur, str(claim_id)):
            return _customer_choice(cur, recorded)
        current = _current_offer(cur, claim_id, customer_id, facts)
        return current.offer if isinstance(current, QuotedOffer) else current


def _claim_request(cur, customer_id: int, request_id: str, claim_id: str, reference: str) -> dict | None:
    payload_hash = sha256(reference.encode("ascii")).hexdigest()
    cur.execute(
        """INSERT INTO public.idempotency_records
               (customer_id, client_request_id, operation_type, canonical_target, payload_hash)
           VALUES (%s, %s, %s, %s, %s) ON CONFLICT (customer_id, client_request_id) DO NOTHING""",
        (customer_id, request_id, OPERATION, claim_id, payload_hash),
    )
    cur.execute(
        """SELECT operation_type, canonical_target, payload_hash, terminal_result
           FROM public.idempotency_records WHERE customer_id = %s AND client_request_id = %s FOR UPDATE""",
        (customer_id, request_id),
    )
    operation, target, stored_hash, result = cur.fetchone()
    if (operation, target, stored_hash) != (OPERATION, claim_id, payload_hash):
        raise HTTPException(
            409, {"code": "request_id_conflict", "message": "This request ID was already used."}, headers=PRIVATE_RESPONSE,
        )
    return result


def _confirm_current(
    cur, claim_id: UUID, customer_id: int, reference: str, digest: str,
) -> ResolutionAcceptance | OfferChanged | OfferAlreadyAccepted | ResolutionNextStep:
    claim_key = str(claim_id)
    # The claim lock also orders this request against uploads and routing decisions.
    cur.execute(
        """SELECT order_id FROM public.order_triage_claims
           WHERE id = %s AND customer_id = %s AND step = 'review' FOR NO KEY UPDATE""",
        (claim_key, customer_id),
    )
    row = cur.fetchone()
    if row is None:
        raise HTTPException(404, "This completed claim is unavailable.")
    order_id, = row
    # Stabilize order status and prevent a missing payment from appearing mid-check.
    cur.execute("SELECT id FROM public.orders WHERE id = %s FOR UPDATE", (order_id,))
    # Align with compensation triggers, including updates to existing allocations.
    cur.execute("SELECT id FROM public.payment_records WHERE order_id = %s FOR NO KEY UPDATE", (order_id,))

    if accepted := _recorded_choice(cur, claim_key):
        return OfferAlreadyAccepted(acceptance=accepted)

    facts = _claim_facts(cur, customer_id, claim_key)
    current = _current_offer(cur, claim_id, customer_id, facts)
    if isinstance(current, ResolutionNextStep):
        return current

    offer = current.offer
    option = next((option for option in offer.options if compare_digest(option.confirmation_reference, reference)), None)
    if option is None:
        return OfferChanged(offer=offer)

    selected = option.model_dump(exclude={"confirmation_reference"})
    choice = "a refund to your original payment method" if isinstance(option, RefundOption) else "store credit"
    accepted = ResolutionAcceptance(
        **offer.model_dump(include=set(ResolutionTerms.model_fields)), acceptance_id=uuid4(),
        accepted_at=datetime.now(timezone.utc), option=selected, message=f"We recorded your choice of {choice}.",
    )
    quote = current.quote
    cur.execute(
        """INSERT INTO public.claim_resolution_acceptances
               (claim_id, order_id, payment_reference, terms_digest, amount_inr, line_amounts, acceptance)
           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
        (claim_key, order_id, quote.payment_reference, digest, accepted.amount_inr,
         Json({line_id: str(amount) for line_id, amount in quote.line_amounts.items()}),
         Json(accepted.model_dump(mode="json"))),
    )
    return accepted


@router.post(
    "/claims/{claim_id}/resolution-offer/confirm", response_model=ResolutionAcceptance,
    responses={409: {"model": OfferChanged | OfferAlreadyAccepted | ResolutionNextStep}},
)
def confirm_resolution_offer(
    claim_id: UUID, confirmation: ConfirmResolution, request_id: RequestId, customer_id: CustomerId,
) -> JSONResponse:
    claim_key, request_key = str(claim_id), str(request_id)
    reference = confirmation.confirmation_reference
    with _transaction(unavailable=UNAVAILABLE) as cur:
        _claim_facts(cur, customer_id, claim_key)
        result = _claim_request(cur, customer_id, request_key, claim_key, reference)
        if result is None:
            _, digest, _ = reference.split(".")
            if not compare_digest(reference, _reference(customer_id, claim_id, digest)):
                raise HTTPException(
                    400, {"code": "invalid_confirmation_reference", "message": "Refresh your resolution offer."},
                    headers=PRIVATE_RESPONSE,
                )
            result = _confirm_current(cur, claim_id, customer_id, reference, digest).model_dump(mode="json")
            cur.execute(
                """UPDATE public.idempotency_records SET terminal_result = %s
                   WHERE customer_id = %s AND client_request_id = %s""",
                (Json(result), customer_id, request_key),
            )
    return JSONResponse(status_code=200 if result["status"] == "choice_recorded" else 409,
                        content=result, headers=PRIVATE_RESPONSE)
