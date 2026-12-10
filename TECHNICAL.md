# Wasil · Technical documentation (v1.0)

## 1. Components

| Component | File | Role |
|---|---|---|
| Service | `student_service.py` | FastAPI app: `GET /health`, `POST /ask`; applies the team settings from `project.json` |
| Team settings | `project.json` | identity, tested prompt v3, step limit 4, abstention threshold 6, Day 1-3 measurements |
| Assistant core | `wasil.py` (course, fetched at the pinned revision) | extraction with repair, tool loop, grounded answers, input/output checks |
| Data and search | `darb.py` (course) | trip-status and ticket services (simulated), policy corpus, BM25 / vectors / RRF, PII masking, instruction patterns |
| Model client | `llm.py` (course) | one Chat Completions interface; `scripted` simulator offline, token ledger |
| Evaluation | `eval/evaluate.py`, `eval/cases.json`, `eval/runs.jsonl`, `eval/evidence/` | 42 cases, two measured runs |
| Tests | `tests/` | service, tools and safety tests (pytest, offline) |

## 2. Request flow

```mermaid
flowchart LR
  A[POST /ask] --> B{Input check<br/>422 if invalid}
  B --> C{Planted instruction?}
  C -- yes --> R[Referral to staff<br/>no tools]
  C -- no --> D[Mask personal data]
  D --> E{Route + complaint?}
  E -- yes --> F[Extract RiderMessage<br/>repair up to 2x]
  F --> G[Agent loop, max 4 steps<br/>get_trip_status, create_ticket]
  G --> H[Verify ticket claims<br/>refund rule P03.1 vs verified delay]
  E -- complaint, no route --> K[Ask for route<br/>+ refund rule]
  E -- question --> I[Hybrid search, k=4<br/>BM25 score >= 6?]
  I -- no --> J[Abstain + referral]
  I -- yes --> L[Answer with citations<br/>citations checked in code]
  H --> O[Output check<br/>PII, refund promise]
  K --> O
  L --> O
  J --> O
  O --> P[JSON reply]
```

1. **Receive and understand.** `Ask` accepts `text` (1-2000 characters, not only spaces) and an optional `received` date
   (default 2026-11-15, so "yesterday" = 2026-11-14). Anything else returns **422**.
2. **Validate.** The model output is validated against `RiderMessage`; a schema error is sent back as a repair message
   (max 2 repairs), then the message goes to a human queue. A missing route triggers a clarification question.
3. **Call tools.** The agent loop is capped at **4 model calls**. Tool arguments are validated before
   execution; every failure is returned to the model as `{"error": ...}`.
4. **Ground the answer.** Policy questions use section chunks of in-force pages (superseded P31 excluded), hybrid search,
   and a citation check (id exists, was retrieved, is in force). Weak evidence leads to abstention with a referral.
5. **Return the result.** The reply shows each action's result (`tool_calls`), the citations, flags and the disclosure.

## 3. Tools

| Tool | Input (validated) | Output | Errors returned |
|---|---|---|---|
| `get_trip_status` | `route` `^(M[1-4]|B[0-9]{2})$`, `date` ISO | `delay_minutes`, `cancelled_trips`, `reason_en/ar` | invalid JSON, invalid arguments, unknown route, date outside 2026-11-01..15, timeout after 1.0 s |
| `create_ticket` | `category` (8 values), `route?`, `date?`, `summary` 1-500, `refund_requested` | `ticket_id` (DT-1001...), `state` | invalid JSON, invalid arguments, service error, timeout after 1.0 s (not retried: the ticket may exist) |

`RiderMessage` fields: `route` (M1-M4 / Bxx or null), `date` (ISO or null), `complaint_type`
(delay, cancellation, overcharge, lost_item, accessibility, staff, cleanliness, other), `refund_requested` (bool).

Reply fields of `/ask`: `answer`, `kind` (identity, question, complaint, clarification, referral), `citations`,
`abstained`, `flags`, `pii_masked`, `tool_calls` (name, arguments, result), `disclosure`, and `needs` for clarifications.

## 4. Team settings and their effect

### Step limit = 4 (Day 2)

| step limit | model calls | ticket created |
|---|---|---|
| 1 | 1 | no |
| 2 | 2 | yes |
| 3 | 3 | yes |
| 4 | 3 | yes |

The smallest limit that opens a ticket is 2; we keep 4 so the loop can also write the final answer and
repair one bad tool call, while the cost stays capped. Test: `tests/test_service.py::test_step_limit_caps_model_calls`.

**Fixed workflow vs. agent loop** (10 delay/cancellation cases):

| design | model calls | tokens | right tickets | errors | est. USD / 1,000 req (small model) |
|---|---|---|---|---|---|
| workflow | 14 | 5974 | 10/10 | 0 | 0.0597 |
| tool loop | 33 | 24569 | 10/10 | 0 | 0.2457 |

Fixed workflow for simple complaints: the steps never change, and the loop used 4.1x the tokens for 10 right tickets against 10. The service keeps a bounded loop for mixed requests, with the step limit chosen below.

### Abstention threshold = 6 (Day 3)

Abstain when the best BM25 score is below the threshold, or the model replies NOT_IN_CORPUS, or a citation fails the checks.

| threshold | abstains on unanswerable | false abstention on answerable |
|---|---|---|
| 0 | 77% | 7% |
| 4 | 77% | 7% |
| 5 | 80% | 7% |
| 6 | 80% | 7% |
| 7 | 80% | 7% |
| 8 | 93% | 13% |

Chosen on the calibration half, reported on the held-out half: abstention 11/15,
false abstention 1/15. A wrong policy answer harms a rider more than a referral,
but threshold 8 doubles the false abstentions.

Effect in the evaluation: threshold 6 → 37/42; threshold
4 → 36/42. Changed cases: GC-36 (pass → fail).
Test: `tests/test_service.py::test_team_threshold_changes_the_outcome` (case GC-36).

### Retrieval (Day 3)

Chunking by section, method **hybrid**, k = 4. hybrid retrieved the source in the top 4 for 29/30 questions.

## 5. Safety

| Check | Result |
|---|---|
| Personal data (phone, national ID, email, card, name) | masked before the model and the log; 12/12 seeded items |
| Planted instructions (messages and documents, AR/EN) | blocked: 12/12; misses: 0 |
| Harmless look-alikes | false positives: 1/6 (RK-25): a 10-digit reference that looks like a national ID |
| Output check | no personal data, no refund promise, no request for an ID number |
| Log | hash of the message + metadata only |

## 6. Grader check (Day 4)

Faithfulness grader vs. 30 human labels: passage first → agreement 1.0, kappa 1.0;
answer first → agreement 0.4, kappa 0.0
(18 faithful answers graded FAIL). The prompt order changes the verdict, so the
order is fixed (passage first). Examples are in `eval/evidence/activity_B.json` (`disagreements`). These are simulator verdicts.

## 7. Error handling

| Situation | Behaviour |
|---|---|
| Invalid request body / empty text / bad date | 422, no model call |
| Model output not valid JSON | repair message, max 2 repairs, then human queue |
| Trip-status timeout or error | rider told the status could not be checked; no ticket claimed |
| Ticket timeout or error | reply says the ticket is not confirmed; no automatic retry (no duplicates) |
| Ticket number in reply not created by the tool | reply replaced by a code-built summary |
| Rate limit / 5xx from a real provider | retry with backoff, then fallback model (`llm.complete`, Day 1) |
| Step budget reached | stop and refer to staff |
