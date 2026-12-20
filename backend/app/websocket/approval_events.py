"""Build matching transcript, socket and telemetry representations of an approval."""

from dataclasses import dataclass
from datetime import datetime, timezone

from app.agents.approval_service import ApprovalClaimOutcome, ApprovalExecutionResult
from app.cancellation import Decision


# A failed claim never ran the requested operation.
_BLOCKED = {
    ApprovalClaimOutcome.IDENTITY_MISMATCH: (
        "failed", "Approval blocked: Identity mismatch.", "Identity mismatch",
    ),
    ApprovalClaimOutcome.SESSION_MISMATCH: (
        "failed", "Approval blocked: Session mismatch.", "Session mismatch",
    ),
    ApprovalClaimOutcome.SIGNATURE_FAILED: (
        "failed", "Approval blocked: Cryptographic signature mismatch or tampering detected.",
        "Signature mismatch or tampering",
    ),
    ApprovalClaimOutcome.EXPIRED: (
        "expired", "This approval request has expired. Please submit a new request if you still need assistance.", None,
    ),
}
_UNAVAILABLE = ("already_claimed", "This action is already being processed or has already been completed.", None)


@dataclass(frozen=True)
class ApprovalEvent:
    approval: dict
    message: str
    outcome: str

    @classmethod
    def blocked(cls, pending: dict, reason: ApprovalClaimOutcome):
        status, message, error = _BLOCKED.get(reason, _UNAVAILABLE)
        card = _card(pending, status)
        if error:
            card["error"] = error
        return cls(card, message, "approval_failed")

    @classmethod
    def executed(cls, pending: dict, result: ApprovalExecutionResult, message: str):
        status = "succeeded" if result.success else "uncertain" if result.is_uncertain else "failed"
        card = _card(pending, status)
        card.update(operation_key=pending.get("operation_key"), authoritative=status != "uncertain")
        if not result.success:
            card["error"] = result.error
        return cls(card, message, f"approval_{status}")

    def workflow_turn(self, session_id, customer_id, architecture_mode):
        return {
            "session_id": session_id, "customer_id": customer_id, "architecture_mode": architecture_mode,
            "outcome": self.outcome, "approval_id": self.approval["approval_id"],
            "approval_action": self.approval["action"], "approval_status": self.approval["status"],
            "pending_approval": False, "escalated": False,
        }

    def frame(self):
        return {
            "type": "agent_response", "message": self.message, "approval": self.approval,
            "agent_name": "Adi", "escalated": False, "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    def finalize(self, session: dict, decision: Decision, domain: str | None) -> bool:
        """Recheck on every conditional write so a late result cannot remove a new proposal."""
        current = session.get("pending_approval")
        if not decision.matches(current) or current.get("operation_key") != self.approval["operation_key"]:
            return False
        session.pop("pending_approval")
        session["conversation_history"].append({
            "role": "agent", "content": self.message, "timestamp": datetime.now(timezone.utc).isoformat(),
            "approval": self.approval,
        })
        workflow = session.get("workflow_state")
        if self.approval["status"] == "succeeded" and domain in ("order", "payment") and isinstance(workflow, dict):
            state = workflow.get(f"{domain}_state")
            if isinstance(state, dict):
                state["domain_status"] = "completed"
        return True


def _card(pending: dict, status: str) -> dict:
    return {
        "approval_id": pending.get("approval_id"), "action": pending.get("action"),
        "params": pending.get("params"), "status": status,
    }
