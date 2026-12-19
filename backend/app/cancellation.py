"""Customer and staff cancellation inputs. Only the final decision is executable."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Cancellation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    reason: Literal["mistake", "price", "delay", "address", "change_item", "payment", "not_needed", "other"]
    explanation: str | None = Field(default=None, min_length=1, max_length=300)

    @model_validator(mode="after")
    def check_explanation(self):
        if (self.reason == "other") != (self.explanation is not None):
            raise ValueError("Only Other requires an explanation.")
        return self


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["approval_response"]
    decision: Literal["confirm", "reject"]
    approval_id: str = Field(min_length=1, max_length=255)
    action: Literal["cancel_order", "process_refund"]
    order_id: int = Field(gt=0)
    client_request_id: str = Field(min_length=1, max_length=255)
    reason: str | None = None
    explanation: str | None = None

    @model_validator(mode="after")
    def validate_reason(self):
        if self.decision == "confirm" and self.action == "cancel_order":
            self.cancellation()
        elif self.reason is not None or self.explanation is not None:
            raise ValueError("Unexpected reason.")
        return self

    def cancellation(self):
        return Cancellation(reason=self.reason, explanation=self.explanation).model_dump(exclude_none=True)

    def matches(self, pending):
        return bool(pending and self.approval_id == pending.get("approval_id")
                    and self.action == pending.get("action")
                    and self.order_id == pending.get("params", {}).get("order_id"))
