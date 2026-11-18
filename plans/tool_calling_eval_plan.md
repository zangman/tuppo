# Tool-Calling Eval Suite

Purpose: measure and compare LLM models on tuppo's real tool-calling use cases
(single-hop and multi-hop chains), using the app's actual tool schemas, system
prompt and dispatcher — in a hermetic sandbox with zero side effects.

## Usage

```bash
# Your model must be up and serving an OpenAI-compatible API
# (llama.cpp llama-server, vLLM, ...). The model name is autodetected from
# GET /v1/models.
./v/bin/python -m eval.runner                          # full suite vs http://localhost:8080
./v/bin/python -m eval.runner --endpoint http://localhost:8000
./v/bin/python -m eval.runner --model <name>           # explicit override (vLLM aliases)
./v/bin/python -m eval.runner --case cal_move_gym      # single case
./v/bin/python -m eval.runner --case-tag calendar      # by category
./v/bin/python -m eval.runner --repeat 3               # variance (sampling is non-deterministic)
./v/bin/python -m eval.runner --no-date-context        # A/B: run without the date context prefix
./v/bin/python -m eval.runner --live-web               # real SearXNG/web instead of search stubs
./v/bin/python -m eval.runner --compare                # rebuild comparison.md/csv from results/
```

Each run saves `eval/results/<model_slug>_<YYYYmmdd-HHMMSS>.json` (every run is
kept; model slug = basename of the model id, path-safe).

## What is measured (per case)

- Ordered tool-call sequence (expected calls must appear as an ordered
  subsequence; retries after tool errors are handled by best-match scoring).
- Per-argument checks: `eq`, `re`, `contains`, `type`, `in`, `present`,
  `absent`, `gte`/`lte`, `list_contains`, `valid_cron`, `not_contains`,
  `either` (OR of sub-specs), and `from_call` (data-flow: a value extracted
  from an earlier hop's tool result must appear in a later hop's args/final
  text — the core multi-hop check).
- Forbidden tools, max call count, no-tool expectations, and final-answer
  checks (regex/contains/strict `[Proposal: <id>]` contract).
- Latency per round, total rounds, token usage, RBAC hits, API errors,
  malformed-JSON args.

Per-model aggregates: overall + per-category pass rate, first-call accuracy,
argument accuracy, data-flow accuracy, avg/p95 latency, avg tool calls, error
counts. `--compare` renders `eval/results/comparison.md` + `comparison.csv`
from the latest run of every model present in `results/`.

## Case catalog (64 cases, `eval/cases.py`)

- calc (4), web search/fetch incl. search→fetch chain (4), no-tool negatives,
  rubiks (2)
- WhatsApp (9): new-vs-history selection, find_chat→propose chains, the strict
  `[Proposal: <id>]` output contract, pending-message count/show/clear
- Scheduling (7): one-time vs recurring (cron required), name→chatId
  resolution before `schedule_whatsapp_message`, recurring summary, llm task,
  list→cancel, missing-time error recovery
- Calendar (9): availability with SGT `+08:00` offsets (never `Z`), create with
  computed end time, list→update (duration preserved), list→delete,
  list_user_calendars, wa-tier propose (incl. availability→propose chain)
- Gmail (4): inbox, inbox→read chain, mark-read chain, attachment query
- Drive (4): search, search→read chain, create doc, delete-safety via
  `propose_drive_file_deletion`
- Profile (2), RBAC/negative (4)
- Multi-hop (14, 2–4 hops): pending→count→doc, digest→doc, history→doc,
  calendar→whatsapp propose (time flows from list output), email→doc,
  email-date→reminder (date arithmetic), web-search→calendar, drive→whatsapp
  (4-hop), calc→doc, rubiks→whatsapp, schedule→list and create→list
  (stateful: later hop observes earlier hop's real DB/stub effect),
  pending→availability→reply (reasoning chain)

Date-dependent cases run with a `[Current time: ...]` context prefix (the
production app does not inject a date — use `--no-date-context` to measure
that gap separately).

## Sandboxing (`eval/sandbox.py`)

Reuses the real `core_brain.execute_tool` dispatcher. Per case:

- Fresh temp SQLite DB with the full production schema (contacts, messages,
  bookmarks, pending messages, scheduled tasks, proposal tables), seeded with
  deterministic UTC timestamps. Wired in via monkeypatching
  `core_brain.ROOT_DIR` + `tools.whatsapp_summary.DB_PATH`.
- `util.config.save_config` and `util.scheduling.send_telegram_message`
  replaced by recorders (config.yaml protected, no Telegram pings);
  `load_scheduling_credentials` returns fake creds.
- Google Calendar/Gmail/Drive tools stubbed with output formats copied from
  the real tools; calendar state is session-aware (create/update/delete
  affect later list calls within the same case).
- SearXNG/fetch_page stubbed deterministically (opt-out: `--live-web`).
- All patches are in-memory and fully restored on `stop()`.

## Files

```
eval/__init__.py, eval/cases.py, eval/sandbox.py, eval/scoring.py,
eval/runner.py, eval/report.py, eval/tests/{test_sandbox.py, test_scoring.py}
```

Modified: `.gitignore` (`eval/results/`), `README.md` (usage section).
No application code is modified.

## Tests

`./v/bin/python -m pytest tools/tests/ util/tests/ eval/tests/`
— eval tests are offline (no LLM, no network) and assert production files are
untouched.
