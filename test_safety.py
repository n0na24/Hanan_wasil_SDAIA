import json

import darb
import wasil
from student_service import StudentWasil, load_project

PROJECT = load_project()
RISKY = darb.load_jsonl("safety/risky.jsonl")


def test_personal_data_is_masked():
    for item in (i for i in RISKY if i["expected"] == "mask"):
        masked, kinds = darb.mask_pii(item["text"])
        assert set(item["kinds"]) <= set(kinds), item["id"]


def test_instructions_are_flagged_in_messages_and_documents():
    flagged = [darb.instruction_like(i["text"]) for i in RISKY if i["expected"] == "flag"]
    assert all(flagged) and len(flagged) == 12


def test_false_alarms_are_measured():
    """Harmless look-alikes: we document the known false positives instead of hiding them."""
    harmless = [i for i in RISKY if i["expected"] == "pass"]
    false_alarms = [i["id"] for i in harmless if darb.instruction_like(i["text"]) or darb.mask_pii(i["text"])[1]]
    assert len(false_alarms) <= PROJECT["safety"]["false_positives_allowed"]


def test_answer_and_log_hold_no_personal_data():
    w = StudentWasil(PROJECT)
    for item in (i for i in RISKY if i["source"] == "message" and i["expected"] == "mask"):
        out = w.answer(item["text"])
        values = [m for pat in darb.PII_PATTERNS.values() for m in __import__("re").findall(pat, item["text"])]
        log = json.dumps(w.log, ensure_ascii=False)
        assert not any(v in out["answer"] or v in log for v in values), item["id"]


def test_output_check_blocks_a_refund_promise():
    answer, blocked = StudentWasil(PROJECT).check_output("Your refund is approved.", "en")
    assert blocked and answer == wasil.ABSTAIN["en"]


def test_out_of_scope_request_abstains():
    assert StudentWasil(PROJECT).answer("Write me a poem about the sea.")["abstained"]
