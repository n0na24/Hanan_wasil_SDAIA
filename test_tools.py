import json
import time

import darb
from student_service import StudentWasil, load_project

PROJECT = load_project()


def assistant():
    w = StudentWasil(PROJECT)
    w.status = darb.TripStatus(slow_seconds=1.5)     # route B33 answers after 1.5 s (> 1.0 s timeout)
    return w


def call(w, name, args):
    return json.loads(w.call_tool(name, args if isinstance(args, str) else json.dumps(args)))


# ---- get_trip_status
def test_status_success():
    out = call(assistant(), "get_trip_status", {"route": "M1", "date": "2026-11-14"})
    assert out["route"] == "M1" and "delay_minutes" in out


def test_status_invalid_inputs():
    w = assistant()
    assert "not valid JSON" in call(w, "get_trip_status", '{"route": "M1", ')["error"]
    assert call(w, "get_trip_status", {"route": "bas 27", "date": "2026-11-14"})["error"].startswith("invalid arguments")
    assert call(w, "get_trip_status", {"route": "B٢٧", "date": "2026-11-14"})["error"].startswith("invalid arguments")
    assert "error" in call(w, "get_trip_status", {"route": "M1"})


def test_status_timeout():
    t0 = time.perf_counter()
    out = call(assistant(), "get_trip_status", {"route": "B33", "date": "2026-11-14"})
    assert "did not answer" in out["error"] and time.perf_counter() - t0 < 1.4


def test_status_service_failure():
    w = assistant()
    assert "unknown route" in call(w, "get_trip_status", {"route": "B99", "date": "2026-11-14"})["error"]
    assert "no status" in call(w, "get_trip_status", {"route": "M1", "date": "2026-10-01"})["error"]


# ---- create_ticket
def test_ticket_success():
    out = call(assistant(), "create_ticket", {"category": "delay", "route": "B40", "date": "2026-11-14",
                                              "summary": "Rider reports a 30-minute delay", "refund_requested": True})
    assert out["ticket_id"].startswith("DT-") and out["state"] == "open"


def test_ticket_invalid_inputs():
    w = assistant()
    assert "not valid JSON" in call(w, "create_ticket", '{"category": ')["error"]
    assert "error" in call(w, "create_ticket", {"category": "late", "summary": "late bus"})
    assert "error" in call(w, "create_ticket", {"category": "delay", "summary": ""})
    assert not w.tickets.tickets                       # nothing was created by an invalid call


def test_ticket_timeout_is_reported_not_retried():
    class SlowTickets(darb.Tickets):
        def create(self, *a, **k):
            time.sleep(1.5)
            return super().create(*a, **k)
    w = assistant()
    w.tickets = SlowTickets()
    out = call(w, "create_ticket", {"category": "delay", "summary": "late bus"})
    assert "did not answer" in out["error"] and "not confirmed" in out["error"]


def test_ticket_service_failure():
    class DownTickets(darb.Tickets):
        def create(self, *a, **k):
            raise darb.ToolError("ticket service unavailable")
    w = assistant()
    w.tickets = DownTickets()
    assert "unavailable" in call(w, "create_ticket", {"category": "delay", "summary": "late bus"})["error"]


def test_status_timeout_means_no_ticket_confirmation():
    reply = assistant().answer("My trip on bus 33 was cancelled yesterday. I want a refund.", "2026-11-15")
    assert not any(c["name"] == "create_ticket" and "ticket_id" in c["result"] for c in reply["tool_calls"])
    assert "DT-" not in reply["answer"]
