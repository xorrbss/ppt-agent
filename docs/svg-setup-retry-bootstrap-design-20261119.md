# SVG setup retry and the checkpoint bootstrap (design, 2026-11-19)

Status: decisions 0-2 of section 9 were approved on 2026-11-19 and implemented
(section 12); decision 3 (reusing finished results, O3) is deferred.

## 1. Problem

A transient failure in the deck setup stages (`content_brief`, `outline`) makes
the workspace operation schedule a retry. The retry attempt then fails every
time, before authoring starts, with `svg_checkpoint_missing`. The deck is lost
although the retry's own setup calls all succeeded.

Observed on 2026-11-19 in 2 of 6 dense 9-slide runs (operation
`230d6e9d-f1b2-4219-bb09-ec57f70e6b97`):

1. Attempt 1: the outline reply was not valid JSON. llmai raised
   `LLMError 500` from a `JSONDecodeError`; the operation logged
   `retry_scheduled` (error code `other`).
2. Attempt 2: content brief and outline both succeeded, then
   `initialize_svg_checkpoints` -> `verify_svg_checkpoint_bootstrap` ->
   `_verified_outline_bootstrap` raised `svg_checkpoint_missing`.

The malformed-JSON case is now retried inside the attempt (`915b9ef61`), and the
slot drift described in 3.4 is fixed (`b157123a4`). Neither touches the general
case: any transient failure after a provider call was recorded (timeout,
connection error, a 5xx) still ends in the same failure on the retry.

## 2. Evidence: the ledger of the failed operation

Admission `3befd750…`, read from the local database:

| attempt | stage | retry_class | state / outcome | actual cost |
| --- | --- | --- | --- | --- |
| 1 | content_brief | initial | reported / succeeded | 82503 |
| 1 | content_brief | retry | reported / succeeded | 82503 |
| 1 | outline | initial | **unavailable / failed** | **none** |
| 2 | content_brief | resume | reported / succeeded | 82503 |
| 2 | content_brief | retry | reported / succeeded | 82503 |
| 2 | outline | resume | reported / succeeded | 11619 |

Usage receipts mirror the calls (one per call, the attempt-1 outline receipt is
`outcome=failed`, `usage_state=unavailable`). Admission counters:
`initial_request_count=4`, `retry_request_count=2`, `retry_request_limit=15`,
`actual_cost_unavailable_count=1`.

Two things stand out. Attempt 2 repeated both content-brief calls although
attempt 1 had already produced a brief (about 165k micro-units spent twice).
And the attempt-1 outline call has no actual cost.

## 3. Why the verifier rejects it

`_verified_outline_bootstrap` is deliberately fail-closed: it must account for
every provider call and receipt of the job before any page checkpoint exists.
It rejects this ledger for four independent reasons. Fixing one is not enough.

1. **Keys are enumerated for the current attempt only.**
   `ProviderUsageScope.public_logical_call_key` appends `.resume-N` for
   attempt N > 1, and the verifier builds the expected key set with
   `attempt_number=job.attempt_number`. Attempt-1 calls (no suffix) match
   nothing, so `expected.get(...)` returns `(None, None)` and it raises.
2. **Receipts are matched by the same attempt-scoped hash.** The attempt-1
   receipts cannot be popped, so the leftover-receipt check also fails.
3. **`_verify_setup_accounting` accepts only successful, reported calls.**
   It requires `outcome == "succeeded"`, `usage_state == "reported"`, an
   actual cost on every call, and `actual_cost_unavailable_count == 0`. A call
   that failed with no reported usage, as in the table, can never pass.
4. **The slot list is maintained apart from the producers.** It listed
   `stream.primary`, the budget retry, expansion and condensation, but not
   `stream.primary.outline-retry` (the page-count retry's slot). The first
   decks to use that retry would have failed the same way. This was found while
   writing this document and fixed in `b157123a4` by sharing one constant; the
   structural cause (a hand-maintained list) remains for every future slot.

The `retry_of_operation_id is not None` condition (an operation retried by a
new operation, as opposed to a new attempt of the same operation) is separate and
stays rejected; see non-goals.

## 4. Invariants that must keep holding

The verifier exists to prevent silent loss and double charging. Any change must
keep all of these:

- I1. Every logical call row has exactly one usage receipt and vice versa.
- I2. Every call belongs to this operation's admission and to a setup stage
  (`content_brief` or `outline`) with `slide_index == -1`.
- I3. The call's idempotency hash is bound to the operation id, stage, ordinal
  and key; nothing the model or the caller supplied can forge it.
- I4. Admission counters equal the sum of the calls, and consumption never
  exceeds the planned request and cost limits.
- I5. No page checkpoint, slide or published result exists yet.
- I6. An unknown provider result (`public_provider_result_unknown`) still stops
  the deck instead of being re-bought.

## 5. Options

### O1. Enumerate every earlier attempt

For attempts 1..N, build the expected keys with that attempt's number and its
retry class (`initial` for attempt 1, `resume` after), and accept the union.

- Smallest change. Same enumeration style as today.
- Reproduces the maintenance problem: the slot list is one more table to keep
  in step with the producers, now multiplied by the attempt count.
- Still needs the accounting change in 6.

### O2. Verify structure, not an enumerated list (recommended)

Keep the producers as the only owner of slot names: a module-level registry
(for example `SETUP_SLOT_REGISTRY` in the producer modules, exposing the stage,
base slot and whether it is a retry) that both the producers and the verifier
import. The verifier then checks, per call:

- stage and slide index are setup-stage values (I2);
- the call's hash equals the hash recomputed from `(operation, stage, ordinal,
  key)` for some registry slot and some attempt `k <= N`, with the `.resume-k`
  suffix rule (I3);
- the matching receipt exists (I1);
- the retry class matches the slot and attempt (`initial`, `resume`, `retry`).

A call whose slot is not in the registry, or whose attempt is greater than the
job's, is rejected exactly as today. A new producer slot is added in one place;
forgetting to register it is caught by a test that walks the producers' call
sites (see 8).

### O3. Reuse completed setup results across attempts

Persist the setup outputs once they succeed (the content brief text and the
outline are already close to this: `job.authored_outline` exists). A retry then
skips the stages that finished and spends only on the failed stage.

- Removes the double purchase seen in section 2 (about 165k micro-units).
- Shrinks the ledger the verifier has to reason about.
- Does not replace O1 or O2: the failed call from attempt 1 stays in the ledger.
- Needs its own design: where the brief is stored, how it is bound to the
  request digest, and what a resume does when the request changed. Treated as a
  follow-up, not part of this change.

### O4. Do not retry the setup stages at the operation level

Fail the operation with an honest code instead of rescheduling. Rejected: it
turns every transient provider hiccup into a lost deck, which is the current
outcome without the misleading code.

Recommendation: **O2, with the accounting rule of section 6.** O3 afterwards.

## 6. Accounting for a failed call without a reported cost

This is the part that needs the owner's decision (point 9.1).

A setup call can fail after the provider received it, with no usage reported
(`state=unavailable`, `outcome=failed`, no actual cost). The admission records
that with `actual_cost_unavailable_count += 1`, and today any non-zero count
fails the verifier.

Proposed rule, applied only to a setup-stage call of an *earlier* attempt:

- the call must be terminal (`outcome=failed`), with a matching receipt
  (`outcome=failed`, `usage_state=unavailable`);
- its cost counts at the call's **estimated** cost, so total consumption is
  never under-reported;
- `actual_cost_unavailable_count` must equal the number of such calls, no more;
- the retry limit and the cost limit still apply to the totals.

The first version of this rule kept the current attempt strict; see section 13 for why that was wrong.
Checked in the reconcile code
(`services/public_operation_admission.py`, the reconcile update near line 1941):
for a call with no actual cost the admission charges `actual_charge =
reserved` (the call's estimated cost) into `actual_consumed_microunits` and
adds one to `actual_cost_unavailable_count`. So the rule above is not a new
accounting convention: it makes the verifier's expected sum equal what the
admission already booked, with the estimate standing in for the missing cost.

## 7. What does not change

- Fail-closed behaviour for anything not provably this operation's setup
  history: a forged hash, a call from a later attempt, an unknown slot, an
  extra or missing receipt, a page-stage call, a published slide.
- `public_provider_result_unknown` handling (I6).
- Admission limits, the deck-level request cap and the planned request math.

## 8. Tests

Offline, without paid calls. The ledger in section 2 is the primary fixture:
build it with the existing `_setup_pair` helpers in
`tests/unit/test_svg_checkpoint_bootstrap.py` (add an attempt-aware variant).

Positive:
- the exact ledger of section 2 verifies at attempt 2;
- attempt 1 failed in `content_brief` instead of `outline`;
- three attempts (failure, failure, success);
- the page-count retry and the budget retry slots in an earlier attempt.

Negative (each must raise `svg_checkpoint_missing`):
- an earlier-attempt call with a forged or foreign idempotency hash;
- a call whose attempt number exceeds the job's;
- a slot absent from the registry;
- a receipt without a call, and a call without a receipt;
- an earlier-attempt call that is `succeeded` but unreported;
- `actual_cost_unavailable_count` higher than the number of failed calls;
- totals above the retry or cost limit;
- an existing page checkpoint or published slide;
- an earlier-attempt page-stage call.

Drift guard (the lesson of 3.4): a test that collects every semantic slot the
setup producers can pass to the provider (outline stream, its retries,
expansion, condensation, content brief rounds) and asserts each is in the
registry the verifier uses.

## 9. Decisions needed from the owner

1. May a failed setup call with no reported cost be accepted for an earlier
   attempt, counted at its estimated cost (section 6)? This relaxes
   `actual_cost_unavailable_count == 0` for setup calls only. If not, the
   retry of any attempt that failed after the provider received the request
   cannot be recovered, and the only remaining fix is O4 or O3 without the
   failed call, which is not possible.
2. Is O2 (registry plus structural verification) acceptable, or should it stay
   an enumeration (O1)? O2 touches the module the previous decisions marked
   fail-closed; it adds, it does not remove, checks.
3. Is O3 (reusing a finished brief or outline across attempts) wanted as the
   next step, given its cost saving, or left out?

## 9a. Source pins: every edit of this module is a reviewed decision

`services/svg_presentation_checkpoint.py` (and
`services/presentation_generation_pipeline.py`) are code-identity files of the
partial-recovery and page-render identities (`svg_partial_recovery.py`
`CODE_IDENTITY_FILES`, anchored in `services/verifier_revisions.py`).
`tests/unit/test_svg_verifier_revisions.py` fails for any edited identity file
until the new source state is either added to the ledger's `reviewed` table
under the current revision (behaviour unchanged, stored evidence keeps
validating) or the revision is bumped (behaviour changed, stored evidence stops
validating).

Consequence found on 2026-11-19: the two commits that edited those files
(`915b9ef61`, `b157123a4`) were pushed and deployed without this step. At the
parent commit `30649dd05` the test passes (58 passed, 1 skipped); at
`b157123a4` seven cases fail (`page-render-code` and `partial-recovery-code`
state, migration and autocrlf checks). Until the new state is registered, a
partial recovery of a deck generated under the previous code is likely to be
refused as an unproven code identity. The same applies to any implementation of
this design, so the implementation commit must include the ledger decision.

## 10. Rollout and verification

- Land behind the existing flow (no new knob): a verifier that accepts more
  histories cannot reject a history that passed before, so no flag is needed.
  The negative tests above are the guard that it still rejects what it rejected.
- Verify offline first with the section 2 fixture, then with one live run of
  the dense 9-slide input that forces a first-attempt failure (for example by
  injecting a provider error in the outline stage of a test deployment), and
  only then read the success rate over several dense runs. A single run varied
  too much to tell before; use the paired approach of
  `scripts/svg_template_eval/README.md`.
- Rollback: revert the verifier commit; stored ledgers are unchanged.

## 11. Non-goals

- Retrying an operation through a new operation (`retry_of_operation_id`).
- Changing provider idempotency, admission limits or pricing.
- Changing what the model is asked, or the outline stage's own retries.

## 12. Implemented (2026-11-19)

Owner decisions: (0) register the new source states as reviewed, behaviour
unchanged; (1) accept an earlier attempt's failed setup call that the provider
reported no usage for, counted at its estimated cost; (2) structural
verification over an enumerated list (O2); (3) defer O3.

What changed:

- `services/svg_presentation_checkpoint.py`
  - `setup_slot_catalogue()` is the one list of setup slots. It gained the
    outline retry slots and the content brief's `.brief-retry` slots; the brief
    retry slots were missing as well (a second drift found while building the
    section 2 fixture: that ledger holds two brief retry calls).
  - `_verified_outline_bootstrap` builds the expected keys for every attempt
    1..N, and remembers which matched call belongs to an earlier attempt.
  - `_verify_setup_accounting(..., earlier=...)` lets an earlier attempt's call
    be `failed`, with usage reported or not. An unreported failure must be
    `state=unavailable`, no cost on call or receipt, and the admission must
    show `actual_cost_unavailable_count` equal to their number and consumption
    at the estimate. Superseded by section 13: this applies to the current
    attempt too. The header-title source accounting stays strict.
- `utils/llm_calls/generate_content_brief.py`: `BRIEF_RETRY_SLOT_SUFFIX`.
- `utils/llm_calls/generate_presentation_outlines.py`: `OUTLINE_RETRY_SLOT_SUFFIX`
  (shared with the verifier) and the in-attempt retry of an unparseable reply.
- `services/verifier_revisions.py`: the new source states of the
  `svg-partial-recovery-code` and `svg-page-render-code` ledgers are registered
  under revision 1. Verified: `test_svg_verifier_revisions.py` passes again.

Tests (`tests/unit/test_svg_checkpoint_bootstrap.py`): the section 2 ledger
verifies at attempt 2 (failure with and without reported usage); nine
rejections (current-attempt failure, wrong unavailable count both ways, an
earlier "success" with no usage, a call from a future attempt, a missing earlier
receipt, an unlisted slot, consumption not booked at the estimate, a failed
call in a page stage); a drift guard that fails when a setup producer exports a
`*_SLOT_SUFFIX` / `*SEMANTIC_SLOT_PREFIX` constant the catalogue does not use.
The two positive tests fail against the previous verifier.

Known limits:

- O2 as built is a catalogue generated for every attempt, not a producer-owned
  registry: producers export their constants and the catalogue imports them. The
  drift guard checks that every exported constant is referenced; a slot whose
  name is not behind such a constant is not caught.
- The staged path is not widened. `_stage_preflight` in
  `services/generation_core/drivers/svg/collect.py` still refuses a job with no
  checkpoints and `attempt_number != 1` (or a resume count) as
  `svg_checkpoint_missing`. The dense runs that failed took
  `initialize_svg_checkpoints`, which this change covers. Whether staged decks
  retry setup stages in production was not established.
- Live behaviour is unmeasured: only the unit fixtures replay the ledger.

## 13. Correction after the first live run (2026-11-19)

The first version accepted a failed setup call only from an *earlier* attempt.
That contradicted the in-attempt retry of an unparseable outline reply
(`915b9ef61`): in a live dense run (operation `6f01ac59-ba65-459f-815f-74f85b0f0ae1`,
attempt 1) the first outline reply was not valid JSON, the same attempt asked
again and the retry succeeded, and the bootstrap then refused the deck with
`svg_checkpoint_missing` because the failed first call belonged to the current
attempt. Each change had its own tests; their combination had none.

Now `_verify_setup_accounting(..., allow_failed=True)` accepts a failed call in
any attempt of the operation, for the bootstrap only. An outcome other than
`failed` (an unknown provider result) is still refused, as are a missing
receipt, an unlisted slot, a wrong unavailable count and consumption that is not
booked at the estimate. The header-title source accounting keeps the strict
rule. The test added for this runs the live shape: a failed `stream.primary`
call and a succeeded `stream.primary.outline-retry` call in attempt 1, with and
without reported usage.

## 14. Correction after replaying real ledgers (2026-11-19)

Sections 12 and 13 were checked against fixtures built with the test helper, not
against real rows. Replaying two real ledgers offline (`_verified_outline_bootstrap`
on the stored rows of operations `230d6e9d-...` and `3d339737-...`) showed both
were still refused, for reasons the fixtures had assumed away:

1. **Failed and cancelled calls had receipts under another key.** A successful
   call's receipt key is built from the call's request id (`receipt-v2:{job}:{request id}:provider`).
   `provider_call_admission` queued that id only on success, so a call that failed or
   was cancelled after the SDK boundary fell back to a per-scope sequence key
   (`receipt-v1:{job}:{operation}:{stage}:{attempt}:{slide}:{sequence}:provider`).
   The verifier only expected the v2 key, so the failed call's receipt was "missing".
2. **Those v1 keys collide.** The sequence restarts in every usage scope and the
   pipeline opens a new outline scope per outline attempt, so a failed first call and its
   failed in-attempt retry (same job attempt, same stage) got the same key and one receipt
   was lost (`3d339737`: 10 calls, 8 receipts).
3. **A cancelled call** (the content brief's own timeout cancelling it) was not accepted.
4. **A call refused before the SDK boundary** (`ProviderSpendFenceRejected`, an attempt that
   had lost its lease) has a ledger row and no receipt at all.

Decision (owner, 2026-11-19, "option 1"): fix the producer, keep the verifier strict.

- `services/provider_usage_instrumentation.py`: a call that fails or is cancelled after the
  SDK boundary queues its request id on a separate list
  (`ProviderUsageScope._failed_receipt_request_ids`); `record_provider_call` takes the receipt
  key of a non-successful outcome from it (`next_failure_receipt_key_hash`), in the same v2
  format. The success list is untouched, so a caller that records no failure receipt cannot
  shift later receipts. A call that never reached the SDK queues nothing.
- `services/svg_presentation_checkpoint.py`: `cancelled` is accepted like `failed`
  (an earlier attempt or the same attempt), with the same sums.
- Tests: the failed first call and failed retry get two distinct keys equal to the
  verifier's expectation (fails on the previous producer); a refusal before the SDK queues
  nothing; cancelled calls verify in both positive scenarios.

Known limits, not fixed here:

- **No receipt for a call refused before the SDK boundary.** The ledger still books it at its
  estimate (`actual_cost_unavailable_count`), but the bootstrap requires one receipt per call,
  so a deck whose ledger holds such a row is still refused. In the observed ledger it came
  from an attempt that had lost its lease while a later attempt ran. Fixing it needs a
  decision: write a zero-request failure receipt for such a call, or let the verifier accept
  a failed call with no receipt. Not decided.
- Ledgers written before this change keep their v1 keys and are not accepted.
- The retried attempts in the parallel run of that day were inflated by the machine sleeping,
  not by a slow provider; see section 16.

## 15. Collapsed outline pages (2026-11-19)

Live run `660e3407-...` failed in about three minutes with `svg_template_title_required`:
the model returned an outline whose first page explained that the requested slide count
could not hold the source, and whose other eight pages were only `##`. Nothing checked
the pages until the template preflight found a page without a title, after the deck had
been set up. This is unrelated to the ledger work above.

`utils/outline_utils.py`: `empty_outline_pages` lists pages with no letter or digit at
all (a page like `##`, not a short page and not a page with several sub-headings), and
`outline_empty_pages_correction` builds the second request, naming the empty pages and
the exact slide count and forbidding notes about the slide count inside a slide.
`services/presentation_generation_pipeline.py`: after parsing, the first outline attempt
with empty pages asks once more (the `.outline-retry` slot the page-count and
unparseable-JSON retries share, so the bootstrap needs no change); a second collapsed
answer fails the deck at the outline with `OUTLINE_PAGES_EMPTY` (HTTP 400) instead of at
the template check. The shared parser and the SSE outline endpoint are not changed.

Limit: the three retries share one extra request, so a first answer that is short or not
JSON and a second that is collapsed is not asked for a third time. The explanation page
itself (the first page of the failed outline) is not detected; only empty pages are.

## 16. The 37-minute stall was the machine sleeping (2026-11-19)

During the parallel measurement three decks stopped together and resumed together, and one
provider call showed 2185 s in flight against a 607 s stage limit. It looked like a hung
provider call whose cancellation did not take effect. It was neither.

Evidence:

- Three decks (`3d339737-...`, `ce8785ca-...`, `21068908-...`) each had their last event
  between 18:54:52 and 18:55:41 and their next one between 19:33:06 and 19:33:07
  (`workspace_operation_events`, gaps of 2246-2295 s).
- Of 261 provider calls in the preceding four hours, exactly one lasted more than 240 s: that
  call, which was in flight for the whole stall. Every stage averaged 10-37 s (brief 83 s).
- The Windows System log shows Modern Standby entered at 18:57:24 (Kernel-Power 506, network
  `Disconnected` at 18:57:32) and left at 19:32:56-57 (507, `Connected`).

A suspended machine stops every timer. The 607 s deadline could not fire until the machine
woke; then it fired at once (`Content brief timed out after 607.3 s ... elapsed=2281.6s`), the
cancelled call was settled at 19:33:06, the operation lease had expired meanwhile
(`provider_workspace_operation_fence_lost`), and the next attempts started. This also explains
the failed call with no receipt in `3d339737-...`: a call row opened by an attempt that had lost
its lease while the machine slept.

Consequences:

- No timeout or cancellation defect exists here; nothing was changed in the code for it.
- Parallel decks are not slower: eight parallel decks after the stall took 443-673 s.
- Any measurement or generation on a machine that can enter standby can be cut by it. Keep it
  awake while running (for example `powercfg /change standby-timeout-ac 0`, plus no connected
  standby on AC), and read a stall that starts and ends for several operations at the same
  instants as the machine, not the provider.
- The "call refused before the SDK boundary has no receipt" case of section 14 therefore
  comes from a lease lost during a suspension. Whether to accept such a row is still open, now
  with that cause known.

## 17. Clarification questions published as slides (2026-11-21)

A measurement request said "one chapter per slide, never merge or split chapters" for a
source of 10 chapters with `n_slides=9`. All 26 outlines the measurement series recorded for
it were the model asking which count to use instead of content, and they were published as
decks. Their shapes:

- 13: the question on every page, byte for byte.
- 3: the question on the first page, then eight copies of one filler page (`## 삭제`
  ("deleted"), the deck title alone, or the question again in another language).
- 10: nine different pages that all talk about the conflict (restating the instructions,
  listing the chapters, "waiting for your confirmation"); one of them also summarised the
  first five chapters.

Detection (`utils/outline_utils.py`, `repeated_outline_pages`): a page is a copy when its
letters and digits, case-folded, equal an earlier page's (Markdown marks and spacing aside);
an outline is judged when copies are at least half of its pages. The rule reads no words, so
it holds in every language. `outline_collapse` checks empty pages first, then copies, and
returns the failure detail and the retry note; the pipeline asks once more in the shared
`.outline-retry` slot and otherwise fails with `OUTLINE_PAGES_REPEATED` (HTTP 400). Stored,
resumed and user-submitted outlines never reach it. Over all 517 outlines stored in the local
database it flags 19: 18 of this request and one 8-page outline whose last five pages repeat
its first three. Six decks with fewer copies than half (a 43-page source deck whose section
title repeats across consecutive pages, a 25-page outline that wrapped) are not flagged; a
near-duplicate measure (character trigrams, Jaccard 0.9) was rejected because it flagged
source-restyle pages that differ only in a page number.

Prevention (`utils/llm_calls/generate_presentation_outlines.py`, user prompt): with a
requested count, the line after `Number of Slides` says the count is fixed, that a different
count implied by the instructions or source is met by combining or shortening, and that a
question or a note about the count never replaces content. The outline prompt is not
revisioned; this is safe because an admitted deck pins its outline after the call and never
sends it again, and the user prompt already carries today's date.

Limit: the third shape (different pages that all discuss the request) is not detected. Source
grounding (share of a page's character 4-grams found in the source) separated it on this one
source (0.00-0.23 against 0.34-0.59 for decks of a second source) but not in general: decks
written from a short source scored 0.23-0.26, and a source in another language than the deck
scores near zero. It was not made a failure. Whether the prompt line prevents that shape needs
a live run of the same request.

## 18. Pages addressed to the requester (2026-11-21, follow-up to section 17)

Detection (`utils/outline_utils.py`, `requester_addressed_pages`): the third shape of section 17,
and a question on the cover followed by content, is now judged by who a page is written to. Four
small documented marker classes are matched per page, in Korean and English: `ask` (a request to
reply, choose or confirm: "지정해 주세요", "진행할까요?", "please confirm", "shall I"), `requester`
(the request or its author: "요청하신", "your instructions"), `deck` (the slide count or what the
writer will write: "슬라이드 수", "11장으로 작성", "작성하겠습니다", "number of slides") and `deferred`
(content withheld: "확인 후 ... 작성하겠습니다", "범위 확정 후 작성", "pending your confirmation").
Each class alone also occurs in real slide text (a rhetorical "왜 지금 바꿔야 할까요?", a proposal's
"요청하신 보고서", a plan's "확정 후 작성"), so a page counts as addressed only with two different
classes, and the outline is judged by structure: one addressed page that also asks something is
enough (the cover question); otherwise addressed pages must be at least half of the outline.
`outline_collapse` checks it after empty pages and copies, and the pipeline uses the same retry
slot (`.outline-retry`) and fails a second such answer with `OUTLINE_PAGES_ADDRESSED_TO_REQUESTER`
(HTTP 400); the pipeline itself is unchanged. Over the 659 non-empty outlines stored locally it
judged exactly the 34 outlines of the conflicting request (20 already caught as copies, 14 new)
and no other; no page of any other outline showed two classes. A broader requester pattern
("사용자 승인") was dropped because it is everyday text in software proposals.

Prevention (`utils/llm_calls/generate_presentation_outlines.py`): the system prompt states once,
right after the grounding rule, that every slide speaks to the audience and never to the requester
(no question, request for confirmation, promise of later writing, or remark about the request,
instructions, sources, scope or slide count; conflicting instructions are settled by the model),
and that the grounding rules are applied silently: an unsupported item is left out rather than
reported missing, unless the source itself calls it undecided. The fixed-count line of the user
prompt now covers both directions and says the count wins, merging sections or splitting one
across slides without comment; its old "never answer with a question" sentence moved into the
system rule. The content brief prompt says the same in one line. Neither prompt is revisioned,
for the reason in section 17.

Analyst voice (advisory only): "... 제안서에 명시되지 않았다", "판단할 수 없다" stood on half or more
of the pages of 23 stored outlines and on fewer pages of 71 more. `outline_absence_statement_pages`
matches a small set of absence statements; an accepted outline with such pages is logged as
`outline advisory: N of M page(s) state that the source lacks something`. It never fails or retries
a deck, since a source can itself say that something is undecided.
