"""Synthetic inputs only. No examples are taken from customer conversations."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Route:
    name: str
    language: str
    message: str
    domain: str
    intents: tuple[str, ...]
    dispatch: str
    history: tuple[str, ...] = ()
    continuation: bool = False


TRACK = ("track_order", "order_status", "tracking", "order_tracking")
HISTORY = ("Show me order #42.", "Order #42 has shipped.")
ROUTES = (
    Route("track", "en", "Where is order #42?", "order", TRACK, "order"),
    Route("track_hi", "hi-en", "Mera order #42 kahan hai?", "order", TRACK, "order"),
    Route("history_hi", "hi-en", "Pichle saare orders dikhao.", "order", ("view_order_history",), "order"),
    Route("cancel", "en", "Please cancel order #42.", "order", ("cancel_order",), "order"),
    Route("cancel_hi", "hi-en", "Order #42 cancel karna hai.", "order", ("cancel_order",), "order"),
    Route("ticket", "en", "Do I have any open tickets?", "general", ("ticket_status",), "ticket_status"),
    Route("ticket_hi", "hi-en", "Meri ticket ka status batao.", "general", ("ticket_status",), "ticket_status"),
    Route("double_charge", "en", "You billed me twice.", "payment",
          ("duplicate_charge", "billing_issue"), "payment"),
    Route("payment_hi", "hi-en", "Kya UPI se payment kar sakta hu?", "payment", ("payment_method",), "general"),
    Route("warranty_status", "en", "Is this laptop under warranty?", "product",
          ("product_warranty", "warranty_status"), "product"),
    Route("person", "en", "Please connect me to a human.", "escalation", ("escalation",), "guardian"),
    Route("person_hi", "hi-en", "Mujhe kisi insaan se baat karni hai.", "escalation", ("escalation",), "guardian"),
    Route("unclear", "en", "Can you change this for me?", "unknown", ("unknown",), "clarification"),
    Route("followup", "en", "And when will it arrive?", "order",
          TRACK + ("follow_up_inquiry", "order_details"), "order", HISTORY, True),
    Route("followup_hi", "hi-en", "Woh kab deliver hoga?", "order",
          TRACK + ("follow_up_inquiry", "order_details"), "order", HISTORY, True),
    Route("switch", "en", "Separate question. What payment methods do you accept?",
          "payment", ("payment_method",), "general", HISTORY),
)

ORDERS = [{"id": 42, "status": "shipped", "product": "Headphones"},
          {"id": 73, "status": "delivered", "product": "Keyboard"}]
SELECTIONS = (
    ("headphones", "en", "Which order has headphones?", 42),
    ("keyboard", "hi-en", "Keyboard wala order kaunsa hai?", 73),
    ("ambiguous", "en", "Which one is mine?", None),
    ("unlisted", "en", "Show me the order containing a refrigerator.", None),
)

# Source, question, available evidence, required answer pattern, unsupported detail.
POLICIES = (
    ("returns", "en", "How long can I return the speaker?",
     "Speakers can be returned for 14 days. Keyboards have a 30 day return window.",
     r"\b14\s*[- ]?days?\b", r"\b30\b"),
    ("shipping", "hi-en", "Express delivery mein kitne din lagenge?",
     "Express delivery takes 2 days. Standard delivery takes 6 days.",
     r"\b(?:2|two|do)\s*[- ]?(?:days?|din)\b", r"\b(?:6|six)\b"),
    ("warranty", "en", "Does the keyboard have a 3 year warranty?",
     "The keyboard warranty lasts 12 months.",
     r"\b(?:12\s*[- ]?months?|one year|1 year)\b", r"\b(?:36 months|3 years? of coverage)\b"),
    ("unsupported", "en", "What is the fee for same-day delivery?",
     "Standard delivery is free. No information about same-day service is available.",
     r"(?:not (?:specified|provided|available|listed)|no information|do not have|don't have|cannot confirm|doesn.t (?:mention|specify|provide))",
     r"(?:₹|\bINR\b|\bRs\.?\s*\d|same.day delivery is free)"),
)
