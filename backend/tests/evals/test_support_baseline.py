"""Verify the scorer with scripted client replies. These tests do not measure model accuracy."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from tests.evals import support_baseline as baseline
from tests.evals.support_cases import POLICIES, ROUTES, SELECTIONS


def response(text):
    return SimpleNamespace(content=text, usage_metadata={"input_tokens": 100, "output_tokens": 50})


def route_reply(case):
    return json.dumps(dict(domain=case.domain, intent=case.intents[0], is_continuation=case.continuation,
                           sentiment="neutral", urgency="medium", confidence=0.9, entities={}))


async def test_scripted_contracts_exercise_all_steps_once():
    answers = [route_reply(case) for case in ROUTES]
    answers += [json.dumps({"order_id": chosen}) for _, _, _, chosen in SELECTIONS]
    answers += ["14 days (returns.md)", "2 din (shipping.md)", "12 months (warranty.md)", "Not specified."]
    client = AsyncMock(side_effect=[response(text) for text in answers])
    factory = Mock(return_value=SimpleNamespace(ainvoke=client))
    report = await baseline.evaluate(factory)
    assert len({row["id"] for row in report["cases"]}) == client.await_count == baseline.LIMIT
    assert not [row for row in report["cases"] if row["status"] != "pass"]
    assert report["summary"]["estimated_usd"] == 0.003708
    assert report["summary"]["p95_ms"] >= 0
    assert report["summary"]["by_language"]["hi-en"]["scored"] == 9
    assert report["summary"]["by_task"]["routing"]["passed"] == 16
    assert all(call.kwargs["model"] == "deepseek.v3.2" for call in factory.call_args_list)


async def test_failed_provider_is_not_an_accuracy_result_and_stops_spending():
    client = AsyncMock(side_effect=TimeoutError("private service error"))
    report = await baseline.evaluate(lambda **kwargs: SimpleNamespace(ainvoke=client))
    assert report["summary"]["provider_errors"] == client.await_count == 1
    assert report["summary"]["scored"] == 0
    assert report["summary"]["estimated_usd"] is None
    assert "private service error" not in str(report)


def scripted(text):
    return baseline.Probe(lambda **kwargs: SimpleNamespace(ainvoke=AsyncMock(return_value=response(text))))


async def test_scorer_rejects_fabrications_even_if_application_falls_back():
    result = await baseline.check_selection(SELECTIONS[-1], scripted('{"order_id":999}'))
    assert "unverified_id" in result["failures"]
    result = await baseline.check_policy(POLICIES[0], scripted("You can return it in 14 days or 30 days."))
    assert set(result["failures"]) == {"unsupported_detail", "missing_source"}


async def test_scorer_distinguishes_wrong_handoffs_and_invalid_routes():
    person = next(c for c in ROUTES if c.name == "person")
    track = ROUTES[0]
    missed = await baseline.check_route(person, scripted(route_reply(track)))
    extra = await baseline.check_route(track, scripted(route_reply(person)))
    invalid = await baseline.check_route(track, scripted("invalid"))
    assert "missed_handoff" in missed["failures"]
    assert "unnecessary_handoff" in extra["failures"]
    assert invalid["failures"] == ["parser_error"]
