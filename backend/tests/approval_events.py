"""Events sent by the final approval buttons."""
def decision_event(approval, request_id, decision="confirm"):
    data = approval.model_dump() if hasattr(approval, "model_dump") else approval
    event = dict(type="approval_response", approval_id=data["approval_id"], action=data["action"],
                 decision=decision, order_id=data["params"]["order_id"], client_request_id=request_id)
    if decision == "confirm" and event["action"] == "cancel_order":
        event["reason"] = "mistake"
    return event
