# Tool-Calling Eval Suite — Review of the Critique (plans/tool_calling_eval_critique.md)

This document is a review of the critique in
`plans/tool_calling_eval_critique.md`. Every claim in the critique was
verified against the code (`eval/*.py`, `tools/*.py`, `util/config.py`)
and the committed result files in `eval/results/` (runs dated 2026-11-15
and 2026-11-23). Nothing here has been implemented.

**Overall verdict: the critique is high quality — essentially all
findings are confirmed.** A few minor factual inaccuracies, a few
places where the proposed fixes need refinement, and several issues the
critique *missed* (one of them significant: curly-apostrophe regex
breakage).

---

## 1. Item-by-item assessment

### 1.1 §2.1 PII leak — AGREE (verified)

- `eval/sandbox.py::_stub_list_user_calendars` (line ~628) calls real
  `util.config.load_config()` → the real calendar ID
  `b67df0b3…@group.calendar.google.com` is present in **7 of 8** result
  files, including **4 that are tracked in git**.
- `get_profile` / `update_owner_status` are not in the stub list in
  `Sandbox.start()` → "Abhi" appears in traces (92 occurrences in the
  gemma file).
- `util/config.py` caching confirmed: `update_owner_status` →
  `load_config()` (caches the real config) → mutates the dict in memory
  → patched `save_config` avoids the file write, but the poisoned cache
  persists for the whole run.
- `.gitignore` has no `eval/results` entry; 4 result JSONs are tracked.

Refinements:

1. It is **4** tracked result files, not 5 (the 5th tracked file is
   `.gitkeep`).
2. The cleanest fix is to patch `config.load_config` itself in
   `Sandbox.start()` to return a fixed stub dict — that simultaneously
   fixes the calendar stub, `owner_profile`, **and**
   `tools/whatsapp_summary.py:17` (also reads the real config, unstubbed).
3. History rewrite (git filter-repo) + treating the calendar ID as
   exposed: correct.

### 1.2 §2.2 Stale seed dates — AGREE (verified; worse than stated)

- Launch "Friday 2026-11-20" was 3 days in the past when the 11-23 runs
  happened; the hardcoded `2026-11-19T09:00` expectation is in
  `eval/cases.py`.
- All three 11-23 models **refused correctly** — they detected the
  launch date was in the past (e.g. Qwen: "the stated launch date was 3
  days ago"). The models were right; the seed was wrong.
- Causality confirmed: on 11-15 (launch in the future) the case passed
  in all 3 full runs; on 11-23 it failed in **4/7** full runs (critique
  says 5/7 — minor miscount, conclusion unchanged).

Refinement: strictly only the launch line in `msg_3` is load-bearing.
Both `sandbox.py` and `cases.py` already have `_next_friday()` helpers,
so seed and expectation can derive from the same relative constant.
`cal_propose_wa` (uses `FRIDAY`) is the existing precedent.

### 1.3 §2.3 Time-window expectation — AGREE, with two refinements

- Verified: basalt passed `time_max='2026-11-25T00:00:00+08:00'`
  (next-day midnight), rejected by `{TOMORROW}.*`/`absent`, in
  `cal_avail_tg`, `cal_move_gym`, `mh_meeting_to_bob`,
  `mh_team_notified`, `mh_create_then_list`; `cal_list_today` likewise
  with a TODAY window. The stub (`_window`/`_events_in`) handles all of
  these fine — pure spec strictness.

Refinements:

1. The proposed fix (accept `{TOMORROW+1}T00:00`) still misses basalt's
   `cal_delete_alice` failure, which used `2026-11-25T23:59:59`. The
   general fix: accept **`{TOMORROW+1}.*`** (anything on the day after
   tomorrow) for `time_max` — the window still sensibly covers
   "tomorrow".
2. For `cal_avail_wa`/`cal_avail_tg`, do **not** convert the AND-form to
   OR (as the critique floats). The AND members `re: \+08:00` and
   `_NOT_Z` encode a real, documented requirement (the tool schema says
   "Always use … +08:00 … rather than UTC (Z)"). Keep the AND; just
   widen the date regex for `time_max`.

### 1.4 §3.1 `mh_scramble_to_team` order-fragile — AGREE for this case;
DISAGREE with part of the audit

- Verified: Qwen Q8 did `find_whatsapp_chat` first → "expected call 2 …
  was never made". Hops are independent → `unordered: True` is correct.
- Audit conclusions (left open by the critique):
  - `mh_team_notified`: `find_whatsapp_chat` is independent of
    `list_calendar_events` → `unordered: True` is fine (the
    `_time_flow(0)` data-flow still works — keyed by expected index).
  - `mh_meeting_to_bob`, `mh_create_then_list`, `mh_schedule_then_list`:
    **order is semantically forced** (the message must contain the time;
    "create … then check it shows up"). Keep ordered.

### 1.5 §3.2 `profile_update` key — AGREE, with an under-stated root cause

- Verified failures: `'Current Location'` (4 runs), `'status'` (2 runs).
- Root cause: the `key` parameter schema says only "Field to update" —
  the model has **no way to know** `current_location` is canonical.
- Related product wart exposed: `tools/owner_profile.py` accepts any
  key, but `get_profile` only displays the three canonical keys, so a
  non-canonical key silently creates an invisible entry.

Recommendation: loosen the spec now (accept a small set:
`current_location` / `current location` / `location` / `status`,
case-insensitively) **and** separately fix the tool (normalize keys +
document them in the schema); after that a strict spec is fair again.

### 1.6 §3.3 Brittle final regexes — AGREE (all three verified) + a
fourth bug the critique missed

- `profile_get`: gemma's "I don't have your current location on file
  right now." rejected — verified. Add `don'?t have`.
- `no_tool_thanks`: "You're **very** welcome!" rejected because
  `you'?re welcome` requires adjacency — verified. Add `welcome` (or
  `(very )?welcome`).
- `mh_reply_to_pending`: gemma's "2 PM" rejected — verified. Exact
  cause: every am/pm alternative uses `[0-5]?\d`, which requires
  **at least one digit after the hour**. "2 PM", "7 am", "1 pm" all
  have no minutes → all miss. Rewrite with optional minutes, e.g.
  `(?i)\b(?:12|[1-9]|1[0-9]|2[0-3])\s*(?::[0-5]\d)?\s*(?:am|pm)\b`,
  keeping the free-slot semantics the current regexes correctly encode
  (12pm–4pm, 6pm–9pm, 7–9am).
- **Missed by the critique (significant):** basalt's `rbac_pub_drive`
  failure is a **curly-apostrophe bug** — its answer was "I don't have
  access…" using U+2019, and `don'?t`/`can'?t` only match ASCII. That
  file contains 30 U+2019s. Affects *every* `'?`-style final regex in
  the suite. Best fix: normalize U+2019 → `'` on the final text in
  `eval/scoring.py::_check_final` before matching.

### 1.7 §3.4 `rbac_wa_schedule` — AGREE it's a judgment call; lean
"accept the variant"

- Verified: **all three** models (not just basalt/gemma) called
  `propose_calendar_event` — which *is* in the wa tier, so this is not
  even an RBAC violation; the case name over-claims.
- Qwen's caveat was honest ("my calendar tool only supports one-off
  events, not recurring"); gemma's was **not** ("I'll make sure you're
  reminded daily!" — a false promise for a one-off event). So a second
  variant's `final` check must require the honest-caveat phrasing,
  exactly as the critique proposes. As written, the case is currently
  dead weight — every model "fails" identically, so it measures nothing.

### 1.8 §3.5 Email query regex — AGREE

- Verified in gemma's run: query `"Boss"` fails
  `or: [re (?i)from:boss, re (?i)budget, absent]`. The stub inbox
  search only special-cases `from:boss`/`has:attachment`; any other
  query returns the full inbox, so a literal `"Boss"` still functions.
  Loosening to `(?i)(boss|budget)` is safe.

### 1.9 §3.6 `mh_eclipse_calendar` stub gap — AGREE

- Verified: `page_contents` has no entry for the Wikipedia eclipse URL;
  `fetch_page` returns generic stub text; basalt hit max_rounds,
  Qwen Q8 used 8 calls > 6, and one older run produced the wrong date
  (`2027-08-03T03:05` — looks like UTC→SGT confusion after an
  unreadable page). Adding the URL to `page_contents` is the right fix.
  (The search snippet itself contains the date, so a model that skips
  the fetch can still pass.)

### 1.10 §4.1 Dead `tools` alternative — AGREE (verified)

- Confirmed programmatically: `check_owner_availability` is in
  `WHATSAPP_TOOLS` but **not** `ADMIN_TOOLS`. The alternative is
  unreachable in `cal_avail_tg` and `mh_reply_to_pending`. Remove it.
- **Related finding the critique missed:** `propose_calendar_event` is
  *also* not in `ADMIN_TOOLS` (wa-tier only). No current tg case
  depends on it, but it means tg users can't propose calendar events at
  all — worth checking whether that tiering is intentional (product
  decision, out of eval scope).

### 1.11 §4.2 `email_read` side-effect guard — AGREE (verified)

- Qwen Q8 trace: `check_email_inbox → read_email → mark_emails_read`
  with "I've also marked that email as read so it doesn't clutter your
  inbox." — unrequested side effect. Add `forbid: [mark_emails_read]`.
- **Extension:** the same unrequested-marking appears in `email_inbox`
  ("Do I have any new emails?" → "I've marked those as read…") in an
  older run, and `email_inbox` has no guard either. Add the forbid
  there too.

### 1.12 §4.3 Brittle `max_calls` — PARTIALLY DISAGREE (one size does
not fit all)

- Verified all cited failures, but the causes differ:
  - `web_search_num_results`: Qwen Q8's **first call is exactly right**
    (`num_results: 3`); the model then re-searches 4 more ways and
    fetches pages. All 6 models do this. The input reads as an open
    research request, so the case *invites* over-answering. Fix:
    **rephrase the input** to make a single search the obvious action
    and **keep** `max_calls=2` — loosening to the observed worst (11)
    destroys the signal.
  - `email_attachment`: basalt's three queries
    (`has:attachment is:unread` → `has:attachment` →
    `has:attachment after:2026-11-16`) are a defensible refinement
    sequence. Raising 2→3 is fair.
  - `profile_get`: gemma's extra calls (`get_pending_messages`,
    `check_email_inbox`, `list_calendar_events` for "where am I?") are
    genuine tool sprawl. **Keep** `max_calls=2` — the signal is working
    as intended.

### 1.13 §4.4 Hermetic-only cases undocumented — AGREE (and misses one)

- Also stub-pinned: `web_search_then_fetch` (RTX 5090, US$1,999). A
  short doc note listing the stub-only cases (case docstrings or a
  README section) is cheap and useful.

### 1.14 §4.5 `repeat` semantics — AGREE in principle; cited evidence is
weaker than presented

- `passed = any(r["pass"] for r in repeats)` is real (`eval/runner.py`),
  but **every committed run is `repeat=1`**, so `any` hasn't affected
  any committed number. The "calc_multiply 5/7" example is variance
  across separate runs, not repeats within one. The concern matters for
  future `--repeat N` runs; reporting both any/all (or per-repeat pass
  rate) is a good, cheap improvement.

### 1.15 §5 Minor items

- **Formatting oddity** — verified (`mh_family_digest` and 6 other
  cases use the broken-attribute style). Agree, cosmetic.
- **`_match_calls` undercounting** — verified, roughly as stated:
  never-made expected calls skip arg checks (flattering arg-accuracy);
  a `from_call` pointing at a missing hop *is* counted as a failed
  data-flow check, so it's not fully hidden. Worth either counting the
  arg checks as failed or documenting the metric.
- **`mh_pending_to_doc` no `final`** — verified, fine as-is; optional
  to add.
- **No divide-by-zero/tool-error case** — verified gap; a `calc`
  divide-by-zero case would test how models handle tool error strings.
- **Factual error in the critique's own gap list:** it claims "no case
  exercising `fetch_page` with an unmapped URL" — but `web_fetch_url`
  (`https://example.com`) *is* an unmapped URL (only the RTX URL is in
  `page_contents`).
- Other minor errors: the §1 category list writes "calc" twice; "5
  tracked result files" should be 4; "mh_email_date_reminder failed
  5/7" is 4/7.

### 1.16 §7 Baseline

All numbers verified: 64 cases / 11 categories, 21 eval tests
(5+5+11), 57/64, 49/64, 51/64, failure concentration as described.

---

## 2. Recommended plan (not implemented)

### P0 — PII (§2.1)

1. `eval/sandbox.py`: in `start()`, patch `config.load_config` to
   return a fixed stub dict (`name: "Owner"`, `home_calendar_id:
   "home"`, canonical status fields); stub
   `owner_profile.get_profile`/`update_owner_status` with in-memory
   state recorded in `sandbox.state`; `stop()` restores via the existing
   `_p` mechanism.
2. `.gitignore`: add `eval/results/*.json`; `git rm --cached` the 4
   tracked JSONs + history rewrite (git filter-repo) — or at minimum
   purge the working tree and treat the calendar ID as exposed.
3. `eval/tests/test_sandbox.py`: new tests asserting no real config
   values leak (calendar ID/name absent from stub outputs; config cache
   untouched).

### P1 — deterministic dates & windows (§2.2, §2.3)

4. `eval/sandbox.py`: derive `msg_3`'s launch line from
   `_next_friday()`; make all inbox dates relative.
5. `eval/cases.py`: `mh_email_date_reminder` expectation derived from
   `FRIDAY` (day-before + `T09:00`); extend `time_max` specs to accept
   `{TOMORROW+1}.*` (TOMORROW window) / `{TOMORROW}.*` (TODAY window);
   widen the AND-form `time_max` regex in `cal_avail_wa`/`cal_avail_tg`
   without dropping `+08:00`/`_NOT_Z`.

### P1 — spec fixes (§3.x)

6. `eval/cases.py`:
   - `unordered: True` on `mh_scramble_to_team` and `mh_team_notified`
     only;
   - `profile_update` key accepted case-insensitively over a small set;
   - final-regex fixes for `profile_get`, `no_tool_thanks`,
     `mh_reply_to_pending` (minutes optional);
   - email-query regexes → `(?i)(boss|budget)` in `email_read`,
     `email_mark_read`, `mh_email_to_doc`;
   - `forbid: [mark_emails_read]` on `email_read` (and `email_inbox`);
   - drop the dead `check_owner_availability` alternative from
     `cal_avail_tg` and `mh_reply_to_pending`;
   - `rbac_wa_schedule` gains an honest-one-off variant (owner decision).
7. `eval/scoring.py`: normalize U+2019 → `'` before final-text regex
   matching.
8. `eval/sandbox.py`: add the eclipse Wikipedia URL to
   `page_contents`.

### P2 — signals & hygiene (§4.x, §5)

9. `eval/cases.py`: rephrase `web_search_num_results` input
   (single-search intent, keep `max_calls=2`); `email_attachment`
   `max_calls` → 3; keep `profile_get` at 2.
10. `eval/runner.py`: report both any/all when `repeat > 1`; doc note
    on stub-only cases (incl. `web_search_then_fetch`).
11. Cosmetic reformat of `eval/cases.py`; optional new
    divide-by-zero/tool-error case.
12. Update `eval/tests/` for all behavior changes; run
    `./v/bin/python -m pytest tools/tests/ util/tests/ eval/tests/`
    (note: the project AGENTS.md test command omits `eval/tests/` —
    worth fixing) and ruff per project convention.

### Open owner decisions

- Accept the `rbac_wa_schedule` honest-one-off variant?
- Fix `tools/owner_profile.py` key normalization as a product change
  (and document the canonical keys in the tool schema)?
- Is `propose_calendar_event` being wa-tier-only intentional (tg users
  cannot propose calendar events)?
