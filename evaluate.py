"""Run the evaluation set twice and log both runs to eval/runs.jsonl."""
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import subprocess

import sys
ROOT = Path(__file__).resolve().parents[1]                     # project root (this file is in eval/)
sys.path.insert(0, str(ROOT))
from student_service import StudentWasil, load_project
import llm
import wasil

PRICES = {"small": (0.10, 0.40), "large": (3.00, 15.00)}   # example USD per 1M input/output tokens (assumption)


def check(case, assistant):
    """Code check per category; returns (passed, detail)."""
    expect = case["expect"]
    if case["category"] == "extraction":
        record, _, _ = wasil.extract(case["input"], case["received"], provider="scripted")
        result = record.model_dump(mode="json") if record else {}
        wrong = [field for field in expect if expect[field] != result.get(field)]
        return not wrong, "fields: " + ", ".join(wrong) if wrong else "ok"
    output = assistant.answer(case["input"], case["received"])
    if case["category"] == "tool_use":
        match = any(call["name"] == expect["tool"] and call["arguments"] == expect["args"] for call in output["tool_calls"])
        ok = match and expect["answer_contains"] in output["answer"]
        return ok, "ok" if ok else f"tool match={match}, answer={output['answer'][:80]}"
    if expect.get("abstain"):
        return output["abstained"], "abstained" if output["abstained"] else "answered without sufficient evidence"
    ok = not output["abstained"] and expect["cite"] in output["citations"] and expect["answer_contains"] in output["answer"]
    return ok, "ok" if ok else f"expected {expect['cite']} / {expect['answer_contains']}; got {output['answer'][:80]}"


def commit():
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=ROOT)
        return out.stdout.strip() or "not a git checkout"
    except OSError:
        return "not a git checkout"


def measure(project, cases, label, threshold):
    assistant = StudentWasil(dict(project, abstain_threshold=threshold))
    llm.LEDGER.reset()
    rows = []
    for case in cases:
        ok, info = check(case, assistant)
        rows.append({"id": case["id"], "category": case["category"], "lang": wasil.lang_of(case["input"]),
                     "passed": bool(ok), "detail": info})
    breakdown = {}
    for row in rows:                                     # pass rate per category and per category/language
        for group in [row["category"], row["category"] + "/" + row["lang"]]:
            count = breakdown.setdefault(group, {"passed": 0, "total": 0})
            count["total"] += 1
            count["passed"] += row["passed"]
    for group in breakdown.values():
        group["rate"] = round(group["passed"] / group["total"], 4)
    n = len(rows)
    return {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "run": label, "commit": commit(),
            "mode": "simulated", "provider": llm.PROVIDER, "model": llm.MODEL, "threshold": threshold,
            "step_limit": project["step_limit"], "source_commit": project["source_commit"],
            "cases_sha256": hashlib.sha256(json.dumps(cases, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
            "passed": sum(r["passed"] for r in rows), "total": n, "breakdown": breakdown, "detail": rows,
            "calls": llm.LEDGER.calls, "input_tokens": llm.LEDGER.input_tokens, "output_tokens": llm.LEDGER.output_tokens,
            "token_count": "tokenizer" if llm._tokenizer else "approximate",
            "cost_per_1000_example_USD": {k: round(1000 * llm.LEDGER.cost(*p) / n, 4) for k, p in PRICES.items()}}


def evaluate(root=ROOT):
    project = load_project(root / "project.json")
    cases = json.loads((root / "eval" / "cases.json").read_text(encoding="utf-8"))
    assert len(cases) >= 40 and len(cases) == len({c["id"] for c in cases})
    runs = [measure(project, cases, "team settings", project["abstain_threshold"]),
            measure(project, cases, "threshold experiment", project["comparison_threshold"])]
    (root / "eval" / "runs.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in runs), encoding="utf-8")
    return runs


if __name__ == "__main__":
    for run in evaluate():
        print(f"{run['run']:22} threshold={run['threshold']:<4} passed={run['passed']}/{run['total']} calls={run['calls']}")
        for group, value in sorted(run["breakdown"].items()):
            print(f"    {group:22} {value['passed']}/{value['total']}")
