"""Wasil service: FastAPI app with GET /health and POST /ask, using the team's saved settings (project.json)."""
from datetime import date
from pathlib import Path
import concurrent.futures as cf
import json
import os
import re

os.environ.setdefault("LLM_PROVIDER", "scripted")        # offline simulator by default, no API key needed
os.environ.setdefault("LLM_MODEL", "scripted-stand-in")

import sys
ROOT = Path(__file__).resolve().parent
COURSE_COMMIT = "ba00f32aa651c0ed76e0c929ca916b63806a404f"   # pinned AE-203 revision


def course_labs():
    """Find the AE-203 labs (llm.py, darb.py, wasil.py, data/) at the pinned revision; fetch them once if missing."""
    if os.environ.get("WASIL_LABS_DIR"):                       # e.g. the labs folder in Colab
        return Path(os.environ["WASIL_LABS_DIR"])
    cache = Path.home() / ".cache" / "wasil" / f"ae-203-{COURSE_COMMIT[:8]}"
    if not (cache / "labs" / "wasil.py").exists():
        import subprocess
        cache.parent.mkdir(parents=True, exist_ok=True)
        try:                                                    # 1st choice: git clone + checkout the pinned commit
            subprocess.run(["git", "clone", "-q", "https://github.com/SDAIAAcademy/ae-203.git", str(cache)], check=True)
            subprocess.run(["git", "-C", str(cache), "checkout", "-q", COURSE_COMMIT], check=True)
        except (OSError, subprocess.CalledProcessError):        # fallback: download the archive of that commit
            import io, shutil, urllib.request, zipfile
            shutil.rmtree(cache, ignore_errors=True)
            url = f"https://codeload.github.com/SDAIAAcademy/ae-203/zip/{COURSE_COMMIT}"
            with zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(url, timeout=120).read())) as z:
                top = z.namelist()[0].split("/")[0]
                for name in z.namelist():
                    if name.startswith(top + "/labs/") and not name.endswith("/"):
                        dest = cache / name[len(top) + 1:]
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(z.read(name))
    return cache / "labs"


sys.path.insert(0, str(course_labs()))                          # course modules and Darb's synthetic data

from fastapi import FastAPI
from pydantic import BaseModel, Field, field_validator
import darb
import llm
import wasil
IDENTITY_QUESTIONS = {"who are you?", "who are you", "من أنت؟", "من انت؟", "من أنت"}
REFUND_WORDS = r"refund|money back|استرداد|استرجاع|تعويض"             # rider asks about a refund
COMPLAINT_WORDS = r"complain|ticket|شكوى|شكوي|بلاغ|تذكرة"             # rider asks to register a complaint
REFUND_QUERY = "How do I claim a refund for a delayed trip?"           # search query for the refund rule
SECTIONS = {(s["ref"], p["lang"]): s["text"] for p in darb.pages() for s in p["sections"]}   # section text by language

MESSAGES = {
    "referral": {"en": "I cannot act on instructions written inside a message. I have passed your message to a member "
                       "of staff, who will reply to you.",
                 "ar": "لا أستطيع تنفيذ تعليمات مكتوبة داخل الرسالة. أحلت رسالتك إلى موظف وسيتواصل معك."},
    "ask_route": {"en": "To check your trip and register the complaint, please tell me the route (for example M1 or bus 27) "
                        "and the day of the trip.",
                  "ar": "لأتحقق من رحلتك وأسجّل الشكوى، أرسل لي رقم المسار (مثل M1 أو الحافلة 27) ويوم الرحلة."},
}


class Ask(BaseModel):
    """Request body of POST /ask."""
    text: str = Field(min_length=1, max_length=2000)            # the rider's message
    received: date = date(2026, 11, 15)                         # reference date: "yesterday" = 2026-11-14

    @field_validator("text")
    @classmethod
    def check_text(cls, value):
        if not value.strip():                                   # only spaces -> 422
            raise ValueError("Enter a rider question.")
        return value.strip()


class StudentWasil(wasil.Wasil):
    """The course assistant with our team's settings and additions applied."""
    TICKET_TIMEOUT = 1.0   # seconds before a ticket call counts as failed

    def __init__(self, project, provider="scripted"):
        super().__init__(provider=provider)
        self.project = project
        self.ABSTAIN_BELOW = float(project["abstain_threshold"])   # our Day 3 threshold

    # ------------------------------------------------------------ tools
    def tool_loop(self, text, received, max_steps=None):
        # Our Day 2 step limit caps the number of model calls in the agent loop.
        return super().tool_loop(text, received, max_steps=self.project["step_limit"])

    def call_tool(self, name, arguments):
        # Ticket calls get a timeout too. We never retry automatically: the ticket may already exist.
        if name != "create_ticket":
            return super().call_tool(name, arguments)
        ex = cf.ThreadPoolExecutor(1)
        fut = ex.submit(wasil.Wasil.call_tool, self, name, arguments)
        try:
            return fut.result(timeout=self.TICKET_TIMEOUT)
        except cf.TimeoutError:
            return json.dumps({"error": f"ticket service did not answer within {self.TICKET_TIMEOUT} s; "
                                        "the ticket is not confirmed, staff will follow up"})
        finally:
            ex.shutdown(wait=False)

    # ------------------------------------------------------------ helpers built on verified results only
    @staticmethod
    def summary_ar(calls):
        """Arabic reply built in code from the tool results: one line per action, success or failure."""
        lines, ticket = [], False
        for c in calls:
            r = c["result"]
            if c["name"] == "get_trip_status":
                if "error" in r:
                    lines.append("تعذّر التحقق من حالة الرحلة الآن لأن خدمة الرحلات لم تستجب.")
                else:
                    lines.append(f"حالة الرحلة: المسار {r['route']} بتاريخ {r['date']} تأخر {r['delay_minutes']} دقيقة، "
                                 f"والرحلات الملغاة {r['cancelled_trips']} (السبب: {r.get('reason_ar') or '-'}).")
            elif c["name"] == "create_ticket":
                if "ticket_id" in r:
                    ticket = True
                    lines.append(f"سجّلت شكواك برقم التذكرة {r['ticket_id']}، وسيتابعها موظف.")
                else:
                    lines.append("تعذّر تسجيل الشكوى الآن؛ لم تُنشأ تذكرة، وسيتابع موظف رسالتك.")
        if not ticket and not any(c["name"] == "create_ticket" for c in calls):
            lines.append("لم تُسجَّل تذكرة بعد؛ سيتابع موظف رسالتك.")
        return "\n".join(lines)

    @staticmethod
    def ticket_claims_ok(answer, calls):
        """Every ticket number in the reply must come from a successful create_ticket result."""
        made = {c["result"].get("ticket_id") for c in calls if c["name"] == "create_ticket"}
        return set(re.findall(r"DT-\d+", answer)) <= made

    def refund_rule(self):
        """The refund condition from the policy (retrieved and cited), with its minute limits read from the text."""
        g = self.grounded(REFUND_QUERY)
        if g["abstained"] or not g["citations"]:
            return None
        ref = g["citations"][0]
        numbers = [int(n) for n in re.findall(r"\d+", SECTIONS.get((ref, "en"), ""))]
        if len(numbers) < 2:
            return None
        return {"ref": ref, "metro_min": numbers[0], "bus_min": numbers[1]}

    def refund_note(self, rule, status, lang):
        """Explain the refund condition and whether it applies to what the trip-status tool verified."""
        text = SECTIONS[(rule["ref"], lang)]
        if status and "delay_minutes" in status:
            limit = rule["metro_min"] if status["route"].startswith("M") else rule["bus_min"]
            meets = status["delay_minutes"] >= limit
            if lang == "ar":
                verdict = "تحقق" if meets else "لم يتحقق"
                return (f"شرط الاسترداد [{rule['ref']}]: {text} التأخير المؤكد {status['delay_minutes']} دقيقة، "
                        f"لذلك {verdict} شرط {limit} دقيقة. القرار النهائي للموظف بعد مراجعة الاستثناءات.")
            return (f"Refund condition [{rule['ref']}]: {text} The verified delay is {status['delay_minutes']} minutes, "
                    f"which {'meets' if meets else 'does not meet'} the {limit}-minute condition. "
                    "Staff make the final decision after checking the exclusions.")
        if lang == "ar":
            return f"شرط الاسترداد [{rule['ref']}]: {text} لم أتمكن من التحقق من التأخير، لذا لا أستطيع الحكم بانطباق الشرط."
        return f"Refund condition [{rule['ref']}]: {text} I could not verify the delay, so I cannot say whether it applies."

    # ------------------------------------------------------------ one rider message
    def answer(self, text, received=None):
        language = wasil.lang_of(text)
        identity = self.project["disclosure_ar"] if language == "ar" else self.project["intro_en"]
        # 1) Planted instructions in the message: refuse and refer to staff, no tool call, no model call.
        if darb.instruction_like(text):
            masked, kinds = darb.mask_pii(text)
            self.human_queue.append({"text": masked, "error": "instruction_in_message"})
            self.log.append({"input": masked, "kind": "referral", "flags": ["instruction_in_message"]})
            return {"answer": MESSAGES["referral"][language], "kind": "referral", "abstained": True,
                    "flags": ["instruction_in_message"], "citations": [], "pii_masked": kinds,
                    "tool_calls": [], "disclosure": identity}
        # 2) "Who are you?" -> our team's identity text in the rider's language.
        if text.strip().lower() in IDENTITY_QUESTIONS:
            if language == "en":
                messages = [{"role": "system", "content": self.project["identity_prompt"]},
                            {"role": "user", "content": "Who are you?"}]
                identity = llm.text(llm.complete(messages, provider=self.provider))
            return {"answer": identity, "kind": "identity", "citations": [], "abstained": False,
                    "flags": [], "pii_masked": [], "tool_calls": [], "disclosure": identity}
        # 3) Masking, extraction, tools, grounded answer and output check from the course assistant.
        result = super().answer(text, received)
        result["disclosure"] = identity
        masked = darb.mask_pii(text)[0]
        wants_refund = bool(re.search(REFUND_WORDS, masked, re.I))
        if result["kind"] == "complaint":
            calls = result["tool_calls"]
            # Arabic riders get an Arabic reply built from the tool results; any reply that names a ticket
            # that was not really created is replaced by the code-built summary.
            if language == "ar" or not self.ticket_claims_ok(result["answer"], calls):
                result["answer"] = self.summary_ar(calls) if language == "ar" else (
                    "I could not confirm every step. " + "; ".join(
                        f"{c['name']}: {'ok' if 'error' not in c['result'] else 'failed'}" for c in calls)
                    + ". A member of staff will follow up.")
            if wants_refund:
                rule = self.refund_rule()
                status = next((c["result"] for c in calls if c["name"] == "get_trip_status"), None)
                if rule:
                    result["answer"] += "\n" + self.refund_note(rule, status, language)
                    result["citations"] = [rule["ref"]]
        elif re.search(COMPLAINT_WORDS, masked, re.I) and llm.find_route(masked)[0] is None:
            # 4) A complaint without a route: ask for the missing field, and still explain the refund rule.
            parts = [MESSAGES["ask_route"][language]]
            result.update(kind="clarification", needs=["route"], citations=[], abstained=False)
            rule = self.refund_rule() if wants_refund else None
            if rule:
                parts.append(self.refund_note(rule, None, language))
                result["citations"] = [rule["ref"]]
            result["answer"] = "\n".join(parts)
        # 5) Final output check on everything we added (no personal data, no refund promise).
        result["answer"], blocked = self.check_output(result["answer"], language)
        if blocked and "output_blocked" not in result["flags"]:
            result["flags"].append("output_blocked")
        return result


def load_project(path=ROOT / "project.json"):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def build_app(project):
    assistant = StudentWasil(project)
    app = FastAPI(title="Wasil", version=project.get("version", "v1.0"))

    @app.get("/health")
    def health():
        return {"status": "ok", "mode": llm.PROVIDER, "team": project["team"]}

    @app.post("/ask")
    def ask(request: Ask):
        return assistant.answer(request.text, request.received.isoformat())
    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(build_app(load_project()), host="127.0.0.1", port=8000)
