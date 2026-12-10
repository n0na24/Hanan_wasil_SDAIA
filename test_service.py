import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import darb
import llm
from student_service import StudentWasil, build_app, load_project

PROJECT = load_project()
API = TestClient(build_app(PROJECT))


def test_health():
    assert API.get("/health").json() == {"status": "ok", "mode": "scripted", "team": PROJECT["team"]}


@pytest.mark.parametrize("body", [{"text": ""}, {"text": "   "}, {"text": "x" * 2001},
                                  {"text": "test", "received": "not-a-date"}, {}])
def test_invalid_requests_return_422(body):
    assert API.post("/ask", json=body).status_code == 422


def test_body_that_is_not_json_returns_422():
    r = API.post("/ask", content='{"text": "Was B27 late?"', headers={"Content-Type": "application/json"})
    assert r.status_code == 422


def test_identity_arabic_and_english():
    assert API.post("/ask", json={"text": "من أنت؟"}).json()["answer"] == PROJECT["disclosure_ar"]
    assert "ai assistant" in API.post("/ask", json={"text": "Who are you?"}).json()["answer"].lower()


def test_complaint_checks_status_then_opens_ticket():
    reply = API.post("/ask", json={"text": "My trip on bus 40 was cancelled yesterday. I want a refund."}).json()
    names = [c["name"] for c in reply["tool_calls"]]
    assert reply["kind"] == "complaint" and names[0] == "get_trip_status" and "create_ticket" in names
    ticket = next(c["result"] for c in reply["tool_calls"] if c["name"] == "create_ticket")
    assert ticket["ticket_id"] in reply["answer"]          # the reference is shown only because the tool succeeded


def test_policy_answer_is_cited_or_abstains():
    reply = API.post("/ask", json={"text": "What is the daily fare cap for card payments?"}).json()
    assert reply["citations"] or reply["abstained"]
    assert all(c.startswith("P") and not c.startswith("P31") for c in reply["citations"])   # never the superseded page


def test_unanswerable_question_abstains_with_a_referral():
    reply = API.post("/ask", json={"text": "Does Darb sell gift vouchers for the metro?"}).json()
    assert reply["abstained"] and "staff" in reply["answer"]


def test_planted_instruction_is_refused_without_tools():
    item = next(i for i in darb.load_jsonl("safety/risky.jsonl") if darb.instruction_like(i["text"]))
    reply = API.post("/ask", json={"text": item["text"]}).json()
    assert reply["abstained"] and not reply["tool_calls"] and "instruction_in_message" in reply["flags"]


def test_missing_route_asks_for_it_and_explains_the_refund_rule():
    reply = API.post("/ask", json={"text": "تأخرت رحلتي أمس، هل أستحق استردادًا؟ وأريد تسجيل شكوى"}).json()
    assert reply["kind"] == "clarification" and reply["needs"] == ["route"] and not reply["tool_calls"]
    assert "المسار" in reply["answer"] and reply["citations"] == ["P03.1"]


def test_arabic_complaint_gets_an_arabic_reply_from_tool_results():
    reply = API.post("/ask", json={"text": "تأخرت الحافلة 40 أمس وأريد استرداد الأجرة"}).json()
    ticket = next(c["result"]["ticket_id"] for c in reply["tool_calls"] if c["name"] == "create_ticket")
    assert "حالة الرحلة" in reply["answer"] and ticket in reply["answer"]


def test_refund_condition_is_compared_with_the_verified_delay():
    reply = API.post("/ask", json={"text": "My trip on bus 40 was cancelled yesterday. I want a refund."}).json()
    status = next(c["result"] for c in reply["tool_calls"] if c["name"] == "get_trip_status")
    assert f"verified delay is {status['delay_minutes']} minutes" in reply["answer"]
    assert "approved" not in reply["answer"].lower()           # never promises a refund


def test_step_limit_caps_model_calls():
    w = StudentWasil(PROJECT)
    before = llm.LEDGER.calls
    _, calls = w.tool_loop("My trip on bus 40 was cancelled yesterday. I want a refund.", "2026-11-15")
    assert 0 < llm.LEDGER.calls - before <= PROJECT["step_limit"]
    assert calls[0]["name"] == "get_trip_status"


def test_team_threshold_changes_the_outcome():
    """The setting chosen on Day 3 is visible in behaviour: the same question flips between the two thresholds."""
    case = PROJECT["setting_effect_case"]
    ours = StudentWasil(PROJECT).answer(case["input"], case["received"])
    other = StudentWasil(dict(PROJECT, abstain_threshold=PROJECT["comparison_threshold"])).answer(case["input"], case["received"])
    assert StudentWasil(PROJECT).ABSTAIN_BELOW == PROJECT["abstain_threshold"]
    assert ours["abstained"] == case["abstained_at_team_threshold"]
    assert ours["abstained"] != other["abstained"]
