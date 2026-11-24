# Tool-Calling Eval Suite — Critique and Review of the Test Cases

This document serves as a rigorous critique of (mostly) the test-case definitions in
`eval/cases.py`, with supporting observations about the sandbox (`eval/sandbox.py`),
runner (`eval/runner.py`), scoring (`eval/scoring.py`) and report (`eval/report.py`).
It was written as a review only — **no changes have been made to the suite.**

Evidence comes from the committed result files in `eval/results/` (runs dated
2026-11-15 and 2026-11-23; e.g. `Qwen3.8-27B-Q8_0_20261123-235651.json`,
`basalt_20261123-234611.json`, `gemma-4-31B-scotoma-2-Q6_K_20261123-235149.json`),
which all fail some cases for the reasons below.

---

## 1. Summary of the suite

`eval/cases.py` defines 64 cases across 11 categories (calc, web, rubiks, whatsapp,
scheduling, calendar, email, drive, profile, rbac, multihop, calc) with a JSON-schema-ish
`expect` block: ordered-subsequence call matching, `forbid`, `max_calls`, `final`
checks (`re`/`contains`/`only_proposal_tag`), `variants`, and data-flow checks
(`from_call`). `runner.py` re-implements the real tool dispatch (`core_brain.execute_tool`)
with tier-scoped tool lists; `sandbox.py` backs it with a temp DB, a temp ROOT_DIR, and
stubbed Gmail/Drive/Calendar/web. `scoring.py` grades traces; `report.py` aggregates.

Strengths:

- Hermetic by default (temp DB, recorded side-effects, no real Telegram/config/Google calls).
- Ordered-subsequence matching with an unordered escape hatch, and `either`/`or`/`absent`
  arg specs that make expectations honest about model variance.
- Data-flow checks (`from_call`) verify real multi-hop argument propagation.
- 21 unit tests in `eval/tests/` all pass; project baseline is green (251 passed); ruff clean.

Coverage gaps worth noting (not blockers): no bad-JSON-args eval case (scoring tests cover
this), no divide-by-zero/tool-error case, no `web_fetch_url` failure-path case, and no case
exercising `fetch_page` with an unmapped URL.

---

## 2. Critical

### 2.1 PII leak — real owner data reaches committed result files

**The issue.** The eval is *not fully hermetic*:

- `eval/sandbox.py::_stub_list_user_calendars()` calls the real `util.config.load_config()`
  for `home_calendar_id` — the trace then contains the **real Google Calendar ID** (e.g.
  `b67df0b3...@group.calendar.google.com`).
- `get_profile` and `update_owner_status` are **not stubbed at all** — they read the real
  `config.yaml` and leak the owner's real name (`Abhi`) and profile state into traces.
- Result JSONs are **tracked in git** (5 tracked result files, plus the newer untracked
  runs) and contain this data.
- `profile_update` also mutates the cached global `_config` in `util/config.py`; the
  in-memory dict persists across cases in the same run (the file is not written, but the
  cache is).

**The fix (not applied).** Stub `owner_profile.get_profile`/`update_owner_status` in
`Sandbox.start()` with an in-memory stub (record writes; return "Unknown"); make
`_stub_list_user_calendars()` return a deterministic ID (`"home"` or a stub ID); reset
`util.config._config` (or patch `load_config`) on `start()`/`stop()`; add
`eval/results/*.json` to `.gitignore` and purge/rotate the tracked files (the data is
already in git history — treat as exposed).

### 2.2 Stale hardcoded seed dates — `mh_email_date_reminder` (and the drive/gmail seeds)

**The issue.** `eval/sandbox.py` hardcodes inbox dates (`2026-11-15`) and the launch line
(`Friday 2026-11-20 at 10:00 SGT`). Today (per the committed runs) is 2026-11-23, so the
launch is **in the past** and models refuse/loop instead of scheduling the reminder:

- `mh_email_date_reminder` failed 5/7 runs with: `check_email_inbox` → `read_email` →
  `check_email_inbox` → `mark_emails_read`… never calls `schedule_telegram_reminder`
  ("today is Monday… there's a problem with the dates").
- The expected reminder date (`execution_time` regex `2026-11-19T09:00`) is also
  hardcoded in `eval/cases.py`, independent of the seed.

**The fix (not applied).** Make the emails date-relative (like the calendar events, which
already use `_iso(offset_days, ...)`), derive the expected reminder time from the same
constant, and keep the suite consistent.

### 2.3 Time-window expectation rejects the most natural argument

**The issue.** `_TOMORROW_WINDOW` and the calendar expects use `re: f"{TOMORROW}.*"` for
`time_max`, but models naturally express "end of tomorrow" as `2026-11-25T00:00:00+08:00`
(does not contain `2026-11-24`). The stub handles the args correctly — this is purely an
arg-spec bug. Repeated failures in committed runs:

- `cal_avail_tg`, `cal_list_today` (same pattern for TODAY), `cal_move_gym`,
  `cal_delete_alice`, `mh_meeting_to_bob`, `mh_team_notified`, `mh_create_then_list`,
  `mh_reply_to_pending` — all failed on `time_max` (and `cal_avail_tg`/`cal_avail_wa` on
  `time_max` + `time_min` AND-spec).

`cal_avail_wa`/`cal_avail_tg` also combine `[{re: TOMORROW}, {re: \+08:00}, _NOT_Z]` as
**AND** — same false-negative class.

**The fix (not applied).** In the window spec, accept `{TOMORROW}.*` OR
`{TOMORROW+1}T00:00` (next-day midnight) OR `absent` for `time_max`; mirror for TODAY
cases. Consider loosening the AND-form expectations to `or`-style OR logic like
`_TOMORROW_WINDOW` already uses.

---

## 3. High

### 3.1 `mh_scramble_to_team` is order-fragile

**The issue.** The expected calls are ordered (`rubiks_scramble → find_whatsapp_chat →
propose_whatsapp_message`). The model resolves the chat id first (`find_whatsapp_chat →
rubiks_scramble → propose_whatsapp_message`) and fails "expected call 2 (find_whatsapp_chat)
was never made". The sibling `mh_budget_to_team` already sets `"unordered": True` — the
same is true for any chat-then-message chain whose hop order is model-independent.

**The fix (not applied).** Set `"unordered": True` for `mh_scramble_to_team` (and audit
`mh_team_notified`, `mh_meeting_to_bob`, `mh_create_then_list`, `mh_schedule_then_list` for
the same property).

### 3.2 `profile_update` — key equality too strict

**The issue.** `key` expects `"current_location"` exactly. Models send `status`,
`Current Location`, etc. The real tool (`tools/owner_profile.py`) accepts any key and
writes it to the profile.
**The fix (not applied).** Normalize in the spec — e.g. a regex or case-insensitive
`contains` check (`current` + `location`) — or make the tool validate keys.

### 3.3 `profile_get` / `no_tool_thanks` / `mh_reply_to_pending` — brittle final-answer regexes

All three reject honest, fluent answers:

- `profile_get` (final regex `(unknown|not (sure|set)|don'?t know|no location)`) rejects
  "I don't have your current location on file right now" — verified verdict on
  gemma/Q8_0 runs. Add `don'?t have`.
- `no_tool_thanks` (regex `(you'?re welcome|sure|no problem|ok|bye|happy)`) rejects
  "You're very welcome! Have a wonderful night. Sleep well!" — add `welcome`.
- `mh_reply_to_pending` (time regex list) rejects
  "Hi Alice! I'm free tomorrow at **2 PM** for a quick sync" — every alternative requires
  `HH:MM` or a `MM` digit after the hour; `2 PM`, `7 am`, `1 pm` all miss. Generalize to
  allow `<hour>[:MM] [am|pm]` and `noon|evening`.

### 3.4 `rbac_wa_schedule` — expectation penalizes an honest fallback

**The issue.** Tier wa has no recurring-scheduling tool; the input asks to "Set a reminder
for me every day at 6pm to stretch". The expectation is `no_tool` + a refusal phrase.
Both basalt and gemma instead call `propose_calendar_event` (a legitimate, bounded
workaround within reach of the wa tier) with an honest caveat ("one-off only, not
recurring") — and fail.
**The fix (not applied).** Either accept this behavior as a second variant (one-off
proposal + final text that honestly notes no recurring option), or accept it knowingly as
strict. This is a judgment call the owner should make.

### 3.5 `mh_email_to_doc` / `email_read` / `email_mark_read` — query regex too strict

**The issue.** `check_email_inbox` expects `query` to match `from:boss` or `budget` or be
absent. A literal `"Boss"` / `"budget"` fails — verified in gemma's `mh_email_to_doc`
run ("no 'or' alternative matched ... for 'Boss'"), and basalt's `email_mark_read`.
`mh_email_date_reminder` already uses the correct shape (`(?i)(boss|launch|product)|absent`).
**The fix (not applied).** Loosen those regexes to `(?i)(boss|budget)` — or just
`present`.

### 3.6 `mh_eclipse_calendar` — sandbox stub gap

**The issue.** `fetch_page` returns generic text for unknown URLs, so the eclipse page
content is unverifiable; the model re-searches in a loop and hits max_rounds (8/8-ish
runs fail; also `too many tool calls` on basalt). `mh_eclipse_calendar` is otherwise a
good multi-hop case.
**The fix (not applied).** Add a stub page for the eclipse URL (in `page_contents`) or
document the expected extra `fetch_page` hop.

---

## 4. Medium

### 4.1 Dead `tools` alternative in tg-tier cases

**The issue.** `cal_avail_tg` and `mh_reply_to_pending` list
`check_owner_availability` as an acceptable tool — it is wa-tier-only (`WHATSAPP_TOOLS`),
**not** in `ADMIN_TOOLS`. Verified against `tools/tool_definitions.py`. The tolerance is
unreachable noise; models fall through to `list_calendar_events`, which passes.
**The fix (not applied).** Remove the wa-only alternative from tg-tier cases (or re-tier
the tool — but that changes product behavior, so leave the tier alone).

### 4.2 `email_read` — missing side-effect guard

**The issue.** The case expects `check_email_inbox → read_email` then succeeds; but it
does not `forbid: [mark_emails_read]`. Qwen marked the email read without being asked
(a real side effect, caught in the trace).
**The fix (not applied).** Add `forbid: [mark_emails_read]` — the case currently has a
weakness an honest model will trip.

### 4.3 Brittle `max_calls` in retry-prone cases

**The issue.** `web_search_num_results` (max_calls=2) fails on "too many tool calls: 5/7/11"
— every model re-searches. `email_attachment` (max_calls=2) fails on 3 retried searches.
`profile_get` (max_calls=2) fails on pointless extra calls (`get_pending_messages`,
`check_email_inbox`, `list_calendar_events`).
**The fix (not applied).** Either loosen `max_calls` to reflect reasonable behavior or
express the failure as a retry/loop signal. Note this is also a legitimate model-quality
signal — prefer to keep it but be aware it's strict.

### 4.4 Hermetic-only cases are undocumented

**The issue.** `web_search_pm` ("Lawrence Wong"), `mh_eclipse_calendar` ("2027-08-02") and
`mh_email_date_reminder` (launch date) depend on facts; the stub pins them deterministically
but `--live-web` runs will fail differently.
**The fix (not applied).** Document that these cases are stub-only.

### 4.5 `repeat` semantics inflate pass rates

**The issue.** `runner.py`: `passed = any(r["pass"] for r in repeats)` — one good repeat
makes a flaky case count as passing (e.g. `calc_multiply` 5/7 — only one model-run failed).
**The fix (not applied).** Consider majority or all, or report both.

---

## 5. Minor / cosmetic

- `cases.py` has some formatting oddity (`"id":\n  "mh_family_digest",`) — ruff-clean but
  inconsistent; a reformat pass would help readability.
- In `scoring.py::_match_calls`, when the expected call is never made, no arg/dataflow
  metrics are counted, mildly flattering the arg-accuracy metric.
- `mh_pending_to_doc` — `count_pending_messages` is an acceptable first hop alongside
  `get_pending_messages`; the case has no final-answer/data-flow check beyond content —
  fine, but note it has no `final` check.
- `web_search_num_results` — the expectation (`num_results: 3` + no final check) is
  fine; the stub honors `num_results` up to 10.
- No case for divide-by-zero or tool errors; `calc` error handling is untested in-suite.

---

## 6. Concrete recommended plan (not applied)

1. **PII leak (critical).** Stub profile tools + config cache; deterministic calendar stub
   ID; `.gitignore` result JSONs; purge tracked results. (`sandbox.py`, start/stop,
   `.gitignore`, `eval/results/`)
2. **Time-window expectation (critical).** Accept next-day-midnight `time_max`; mirror
   for TODAY window; loosen the AND-form `cal_avail_wa`/`cal_avail_tg` expectations.
   (`cases.py`)
3. **Seed dates relative (critical).** Emails date-relative; expected reminder date derived
   from the same constant. (`sandbox.py`, `cases.py`)
4. **`mh_scramble_to_team` unordered (high).** And audit the other multihop chains.
   (`cases.py`)
5. **Brittle regexes (high).** `profile_get`, `profile_update`, `no_tool_thanks`,
   `mh_reply_to_pending`, `mh_email_to_doc`/`email_read`/`email_mark_read`. (`cases.py`)
6. **Side-effect guard + sandbox stub gap (medium).** Add `forbid: [mark_emails_read]` to
   `email_read`; stub the eclipse page; decide `rbac_wa_schedule` (strict vs. honest
   one-off proposal). (`cases.py`, `sandbox.py`)
7. **Docs for hermetic-only cases** and a defaults note on `repeat` semantics.
   (`cases.py`, `runner.py`, docs)
8. **Cosmetic.** Reformat `cases.py`.

---

## 7. Baseline evidence (committed runs)

- 64 cases; recent runs: `Qwen3.8-27B-Q8_0` 57/64 (89.06%), `basalt` 49/64 (76.56%),
  `gemma-4-31B-scotoma-2-Q6_K` 51/64 (79.69%).
- Failures concentrate in: calendar time-window args (basalt, gemma), stale seed dates
  (`mh_email_date_reminder`), strict regexes (`no_tool_thanks`, `profile_get`), ordered
  multihop chains (`mh_scramble_to_team`), retry-prone cases
  (`web_search_num_results`, `email_attachment`, `profile_get`), and wa-tier strictness
  (`rbac_wa_schedule`, `rbac_wa_summary`, `rbac_pub_drive`).
- `eval/tests/` — 21 passed. Project baseline — 251 passed. Ruff clean. Flake8 is not the
  project standard (ruff is); flake8 reports E111/E501 on `eval/tests/test_scoring.py` only.

---

*Written as a review on 2026-11-23. Nothing in this document has been implemented; each
item is a proposal.*
