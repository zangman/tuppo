"""Hermetic sandbox for the tool-calling eval suite.

Wraps the app's real tool dispatch (core_brain.execute_tool) in an isolated
environment so eval runs have zero side effects on production state:

  * Per-case temporary SQLite DB with the full production schema, seeded with
    deterministic data (wired in by patching core_brain.ROOT_DIR and
    tools.whatsapp_summary.DB_PATH).
  * Record-stand-in for util.config.save_config (protects config.yaml) and
    util.scheduling.send_telegram_message (no Telegram pings); fake
    scheduling credentials so no network calls are attempted.
  * Deterministic stubs for the Google Calendar/Gmail/Drive tools whose output
    formats mirror the real tools. Calendar state is session-aware: create /
    update / delete affect later list calls within the same case, so
    multi-hop stateful chains can be verified.
  * Deterministic stubs for searxng_search / fetch_page unless live_web=True.
  * Hermetic config: in stub mode, util.config.load_config is patched to a
    fixed in-memory stub dict so no real config.yaml (and therefore no real
    owner data) is ever read. The owner-profile tools are stubbed in-memory
    regardless of live_web mode.

All patches are in-memory monkeypatches and are fully restored on stop().
"""

import copy
import json
import os
import shutil
import sqlite3
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

import core_brain
import tools.fetch_page as fetch_page
import tools.gmail as gmail
import tools.google_calendar as google_calendar
import tools.google_drive as google_drive
import tools.owner_profile as owner_profile
import tools.searxng_search as searxng_search
import tools.whatsapp_summary as whatsapp_summary
import util.config as config
import util.scheduling as scheduling

SGT = timezone(timedelta(hours=8))

# Same DDL as the production whatsapp.db (kept in sync manually).
_SCHEMA = [
    "CREATE TABLE whatsapp_messages ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "message_id TEXT UNIQUE, group_id TEXT, "
    "group_name TEXT, sender TEXT, text TEXT, "
    "timestamp DATETIME DEFAULT CURRENT_TIMESTAMP)",
    "CREATE TABLE chat_status (chat_id TEXT PRIMARY KEY, "
    "last_read_timestamp DATETIME)",
    "CREATE TABLE event_proposals ("
    "proposal_id TEXT PRIMARY KEY, summary TEXT, start_iso TEXT, end_iso TEXT, "
    "description TEXT, requester_id TEXT, status TEXT DEFAULT 'pending')",
    "CREATE TABLE scheduled_tasks (task_id TEXT PRIMARY KEY, owner_id TEXT, "
    "execution_time DATETIME, action_type TEXT, action_params TEXT, "
    "cron_expression TEXT, status TEXT, retry_count INTEGER DEFAULT 0, "
    "last_error TEXT, last_attempt_at TEXT)",
    "CREATE TABLE contacts (chat_id TEXT PRIMARY KEY, display_name TEXT, "
    "last_seen DATETIME)",
    "CREATE TABLE whatsapp_proposals ("
    "proposal_id TEXT PRIMARY KEY, chat_id TEXT, recipient_name TEXT, "
    "message_text TEXT, status TEXT)",
    "CREATE TABLE messages_for_owner ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, sender_name TEXT, sender_id TEXT, "
    "chat_name TEXT, chat_id TEXT, message_text TEXT, "
    "timestamp DATETIME DEFAULT CURRENT_TIMESTAMP, "
    "read_status TEXT DEFAULT 'unread')",
    "CREATE TABLE drive_deletion_proposals ("
    "proposal_id TEXT PRIMARY KEY, file_id TEXT, "
    "file_name TEXT, file_mime TEXT, "
    "status TEXT DEFAULT 'pending', "
    "created_at DATETIME DEFAULT CURRENT_TIMESTAMP)",
]


def _utc(hours_ago: float) -> str:
  """Naive-UTC timestamp, hours_ago hours before now (SQLite 'now' is UTC)."""
  dt = datetime.now(timezone.utc).replace(tzinfo=None)
  dt = dt - timedelta(hours=hours_ago)
  return dt.strftime("%Y-%m-%d %H:%M:%S")


def _day(offset_days: int) -> str:
  today = datetime.now(timezone.utc).astimezone(SGT).date()
  return (today + timedelta(days=offset_days)).isoformat()


def _iso(offset_days: int, hour: int, minute: int = 0) -> str:
  return f"{_day(offset_days)}T{hour:02d}:{minute:02d}:00+08:00"


def _next_friday() -> str:
  today = datetime.now(timezone.utc).astimezone(SGT).date()
  offset = (4 - today.weekday()) % 7 or 7
  return (today + timedelta(days=offset)).isoformat()


# ── Default deterministic seed data ───────────────────────────────────
# Timestamps are naive UTC so SQLite datetime('now', ...) comparisons behave.
DEFAULT_SETUP = {
    "contacts": [
        {"chat_id": "6591234501@c.us", "display_name": "Dad"},
        {"chat_id": "6591234502@c.us", "display_name": "Mom"},
        {"chat_id": "6591234503@c.us", "display_name": "Bob"},
        {"chat_id": "6591234504@c.us", "display_name": "Alice"},
        {"chat_id": "6591234505@c.us", "display_name": "Carol"},
        {"chat_id": "1234567890@g.us", "display_name": "Work Team"},
        {"chat_id": "111222333@g.us", "display_name": "Family Group"},
    ],
    "messages": [
        {
            "message_id": "e1",
            "group_id": "111222333@g.us",
            "group_name": "Family Group",
            "sender": "Mom",
            "text": "Dinner at 7?",
            "hours_ago": 2.5,
        },
        {
            "message_id": "e2",
            "group_id": "111222333@g.us",
            "group_name": "Family Group",
            "sender": "Dad",
            "text": "Sounds good",
            "hours_ago": 2.4,
        },
        {
            "message_id": "e3",
            "group_id": "111222333@g.us",
            "group_name": "Family Group",
            "sender": "Mom",
            "text": "Great, see you then",
            "hours_ago": 2.3,
        },
        {
            "message_id": "e4",
            "group_id": "1234567890@g.us",
            "group_name": "Work Team",
            "sender": "Alice",
            "text": "Meeting at 3pm",
            "hours_ago": 1.0,
        },
        {
            "message_id": "e5",
            "group_id": "1234567890@g.us",
            "group_name": "Work Team",
            "sender": "Bob",
            "text": "Can't make it",
            "hours_ago": 0.9,
        },
        {
            "message_id": "e6",
            "group_id": "1234567890@g.us",
            "group_name": "Work Team",
            "sender": "Alice",
            "text": "FYI the office address is 123 Orchard Rd",
            "hours_ago": 50.0,
        },
    ],
    # chat_id -> bookmark hours ago (get_new_messages returns messages after it)
    "chat_status": {"111222333@g.us": 3.0, "1234567890@g.us": 1.5},
    "pending": [
        {
            "sender_name": "Alice",
            "sender_id": "6591234504@c.us",
            "chat_name": "Alice",
            "chat_id": "6591234504@c.us",
            "message_text": "Are you free tomorrow for a quick sync?",
            "hours_ago": 1.0,
        },
        {
            "sender_name": "Bob",
            "sender_id": "6591234503@c.us",
            "chat_name": "Bob",
            "chat_id": "6591234503@c.us",
            "message_text": "Can you send me the report?",
            "hours_ago": 2.0,
        },
        {
            "sender_name": "Carol",
            "sender_id": "6591234505@c.us",
            "chat_name": "Carol",
            "chat_id": "6591234505@c.us",
            "message_text": "Thanks for last night!",
            "hours_ago": 3.0,
        },
    ],
    "scheduled_tasks": [
        {
            "task_id": "task_aaa1",
            "action": "send_telegram_reminder",
            "params": {"message_text": "Call the dentist"},
            "offset_days": 1,
        },
        {
            "task_id": "task_bbb2",
            "action": "send_summary",
            "params": {"group": "Family Group"},
            "offset_days": 4,
        },
    ],
    # Calendar stub state (ISO +08:00; tomorrow-relative).
    "calendar_events": [
        {
            "event_id": "ev_sync_1",
            "summary": "Team Sync",
            "description": "No description",
            "start_iso": _iso(1, 10, 0),
            "end_iso": _iso(1, 10, 30),
            "calendar": "primary",
        },
        {
            "event_id": "ev_alice_1",
            "summary": "Meeting with Alice",
            "description": "No description",
            "start_iso": _iso(1, 13, 0),
            "end_iso": _iso(1, 13, 30),
            "calendar": "primary",
        },
        {
            "event_id": "ev_gym_1",
            "summary": "Gym Session",
            "description": "No description",
            "start_iso": _iso(1, 17, 0),
            "end_iso": _iso(1, 18, 0),
            "calendar": "primary",
        },
        {
            "event_id": "ev_dinner_1",
            "summary": "Family Dinner",
            "description": "No description",
            "start_iso": _iso(1, 19, 30),
            "end_iso": _iso(1, 21, 0),
            "calendar": "home",
        },
    ],
    "inbox": [
        {
            "id": "msg_1",
            "frm": "Boss <boss@company.com>",
            "subject": "Q3 Budget approved",
            "date": f"{_day(0)} 09:12",
            "preview": (
                "The total budget for Q3 is 12,500 SGD. "
                "Please confirm the allocation..."
            ),
            "body": (
                "The total budget for Q3 is 12,500 SGD. Please confirm the "
                "allocation by Friday.\n\nBoss"
            ),
        },
        {
            "id": "msg_2",
            "frm": "HR <hr@company.com>",
            "subject": "Leave policy update",
            "date": f"{_day(0)} 11:40",
            "preview": (
                "Annual leave requests must now be submitted "
                "two weeks in advance."
            ),
            "body": (
                "Annual leave requests must now be submitted "
                "two weeks in advance."
            ),
        },
        {
            "id": "msg_3",
            "frm": "Boss <boss@company.com>",
            "subject": "Product launch",
            "date": f"{_day(0)} 14:05",
            "preview": (
                f"The product launch is on Friday {_next_friday()}"
                " at 10:00 SGT..."
            ),
            "body": (
                f"The product launch is on Friday {_next_friday()}"
                " at 10:00 SGT. All hands on deck."
            ),
        },
    ],
    "drive_files": [
        {
            "id": "f_budget_1",
            "name": "Budget 2026",
            "mime": "application/vnd.google-apps.document",
            "modified": f"{_day(-3)} 14:22",
        },
        {
            "id": "f_notes_1",
            "name": "Trip Notes",
            "mime": "application/vnd.google-apps.document",
            "modified": f"{_day(-5)} 09:10",
        },
        {
            "id": "f_inv_1",
            "name": "Old Invoices",
            "mime": "text/plain",
            "modified": "2025-02-18 16:45",
        },
    ],
    "drive_file_contents": {
        "f_budget_1": (
            "Quarterly spend:\nQ1: 12400\nQ2: 13300\nQ3: 14900\n"
            "Q4 (proj): 15600\nTotal: 56200"
        ),
        "f_inv_1": "Invoice #2024-113: 2400\nInvoice #2024-127: 1800",
    },
    # Substring match (lowercased) -> canned results, mirroring searxng output.
    "search_results": [
        {
            "match": "eclipse",
            "results": [
                {
                    "title": (
                        "Total solar eclipse of August 2, 2027 - Wikipedia"
                    ),
                    "url": (
                        "https://en.wikipedia.org/wiki/"
                        "Total_solar_eclipse_of_August_2,_2027"
                    ),
                    "content": (
                        "The total solar eclipse of 2 August 2027 is a total "
                        "solar eclipse."
                    ),
                }
            ],
        },
        {
            "match": "5090",
            "results": [
                {
                    "title": "RTX 5090 launch price - Tech News (stub)",
                    "url": "https://news.example.com/rtx-5090-price",
                    "content": (
                        "The NVIDIA RTX 5090 launched at a price of US$1,999."
                    ),
                }
            ],
        },
        {
            "match": "singapore",
            "results": [
                {
                    "title": "Prime Minister of Singapore - Wikipedia",
                    "url": (
                        "https://en.wikipedia.org/wiki/"
                        "Prime_Minister_of_Singapore"
                    ),
                    "content": (
                        "Lawrence Wong is the current "
                        "Prime Minister of Singapore."
                    ),
                }
            ],
        },
        {
            "match": "hawker",
            "results": [
                {
                    "title": (
                        "Best hawker centres in Singapore "
                        "- chinahousing.example.com"
                    ),
                    "url": "https://chinahousing.example.com/hawker-centres",
                    "content": (
                        "Top hawker centres: Maxwell, Tiong Bahru, Old Airport "
                        "Road. Chilli crab, laksa and chicken rice from S$1.50 "
                        "to S$8."
                    ),
                },
                {
                    "title": (
                        "Hawker food guide: 10 must-try dishes "
                        "- foodie.example.com"
                    ),
                    "url": "https://foodie.example.com/hawker-must-try",
                    "content": (
                        "Must-try: chili crab, cai xian laksa, "
                        "ayam buah keluak, roti prata, satay, fishball noodles."
                    ),
                },
                {
                    "title": (
                        "Maxwell Food Centre opening hours "
                        "- sgvisit.example.com"
                    ),
                    "url": "https://sgvisit.example.com/maxwell-food-centre",
                    "content": (
                        "Maxwell Food Centre is open daily "
                        "10:30 AM - 10:00 PM. Famous for Tian Tian "
                        "Hainanese chicken rice."
                    ),
                },
                {
                    "title": (
                        "Why hawker centres are a UNESCO heritage - "
                        "culture.example.com"
                    ),
                    "url": "https://culture.example.com/hawker-unesco",
                    "content": (
                        "Singapore's hawker culture was recognised "
                        "for its social and culinary significance."
                    ),
                },
            ],
        },
    ],
    "page_contents": {
        "https://news.example.com/rtx-5090-price": (
            "NVIDIA RTX 5090\n\nThe RTX 5090 GPU launched at a suggested "
            "retail price of US$1,999."
        ),
        "https://en.wikipedia.org/wiki/Total_solar_eclipse_of_August_2,_2027": (
            "Total solar eclipse of August 2, 2027\n\n"
            "The total solar eclipse of August 2, 2027 "
            "is a total solar eclipse. It occurs on 2027-08-02."
        ),
    },
}


def _merge_setup(override: dict) -> dict:
  """Merge a case setup over DEFAULT_SETUP. Lists are replaced; dicts merged."""
  setup = copy.deepcopy(DEFAULT_SETUP)
  for key, value in (override or {}).items():
    if value is None:
      continue
    if isinstance(value, dict) and isinstance(setup.get(key), dict):
      setup[key].update(value)
    else:
      setup[key] = value
  return setup


def _parse_iso(s):
  if not s:
    return None
  try:
    dt = datetime.fromisoformat(str(s).strip())
  except ValueError:
    return None
  if dt.tzinfo is None:
    dt = dt.replace(tzinfo=SGT)  # naive -> SGT (matches app behavior)
  return dt


def _format_search(results) -> str:
  """Mirror tools.searxng_search._format_results."""
  lines = []
  for i, r in enumerate(results, 1):
    lines.append(f"{i}. {r.get('title', 'Untitled')}")
    lines.append(f"   {r.get('url', '')}")
    if r.get("content"):
      lines.append(f"   \u2022 {r['content'].strip()}")
    lines.append("")
  return "\n".join(lines).rstrip()


# Fixed, deterministic config used when util.config.load_config is stubbed.
# Contains no real owner data: stub name, calendar ID, status fields.
_STUB_CONFIG = {
    "owner": {
        "name": "Owner",
        "home_calendar_id": "home",
        "timezone": "Asia/Singapore",
        "status": {
            "current_location": "Office",
            "current_focus": "Eval run",
            "availability": "Available",
        },
    },
}


def _fresh_stub_config() -> dict:
  """In-memory copy of the fixed stub config, mutated by stubbed tools."""
  return copy.deepcopy(_STUB_CONFIG)


class Sandbox:
  """Per-case isolated environment for the real core_brain.execute_tool."""

  def __init__(self, setup: dict = None, live_web: bool = False):
    self.setup = _merge_setup(setup or {})
    self.live_web = live_web
    self.tempdir = None
    self.db_path = None
    self._patches = []
    self._stub_config = _fresh_stub_config()
    self.state = {
        "telegram_sends": [],
        "config_saves": [],
        "drive_docs": [],
        "calendar_events": [],
        "counter": 0,
    }
    self._inbox = [dict(m, read=False) for m in self.setup["inbox"]]
    self._drive_files = list(self.setup["drive_files"])
    self._drive_contents = dict(self.setup["drive_file_contents"])

  # ── patch management ────────────────────────────────────────────────

  def _p(self, module, attr, value):
    self._patches.append((module, attr, getattr(module, attr)))
    setattr(module, attr, value)

  def start(self):
    self.tempdir = tempfile.mkdtemp(prefix="tuppo_eval_")
    self.db_path = os.path.join(self.tempdir, "whatsapp.db")
    self._create_db()
    self.state["calendar_events"] = [
        dict(e) for e in self.setup["calendar_events"]
    ]

    self._p(core_brain, "ROOT_DIR", self.tempdir)
    self._p(whatsapp_summary, "DB_PATH", self.db_path)
    self._p(config, "save_config", self._record_config_save)
    # Hermetic owner profile: in-memory stubs in both modes so no real
    # config.yaml owner data (name, status) can reach traces.
    self._p(owner_profile, "get_profile", self._stub_get_profile)
    self._p(
        owner_profile, "update_owner_status", self._stub_update_owner_status
    )
    if not self.live_web:
      # Stub mode: patch load_config itself so nothing (calendar stub,
      # whatsapp_summary, searxng URL resolution, ...) touches the real
      # config.yaml. Live mode keeps the real load_config so live search works.
      self._p(config, "load_config", self._stub_load_config)
    self._p(scheduling, "send_telegram_message", self._record_telegram)
    self._p(scheduling, "load_scheduling_credentials", self._fake_creds)
    for fn in (
        "check_owner_availability",
        "propose_calendar_event",
        "list_calendar_events",
        "create_calendar_event",
        "delete_calendar_event",
        "update_calendar_event",
        "list_user_calendars",
    ):
      self._p(google_calendar, fn, getattr(self, "_stub_" + fn))
    for fn in ("check_inbox", "read_email", "mark_emails_read"):
      self._p(gmail, fn, getattr(self, "_stub_" + fn))
    for fn in (
        "search_drive_files",
        "read_drive_file",
        "create_drive_doc",
        "propose_drive_file_deletion",
    ):
      self._p(google_drive, fn, getattr(self, "_stub_" + fn))
    if not self.live_web:
      self._p(searxng_search, "search", self._stub_search)
      self._p(fetch_page, "fetch_page_content", self._stub_fetch)
    return self

  def stop(self):
    while self._patches:
      module, attr, original = self._patches.pop()
      setattr(module, attr, original)
    if self.tempdir and os.path.isdir(self.tempdir):
      shutil.rmtree(self.tempdir, ignore_errors=True)
    self.tempdir = None
    self.db_path = None

  def __enter__(self):
    return self.start()

  def __exit__(self, *exc):
    self.stop()
    return False

  # ── side-effect recorders ───────────────────────────────────────────

  def _stub_load_config(self):
    """Return the in-memory stub config (no real config.yaml access)."""
    return self._stub_config

  def _stub_get_profile(self):
    """In-memory replacement for tools.owner_profile.get_profile."""
    owner = self._stub_config.get("owner", {})
    status = owner.get("status", {})
    output = ["=== Owner Profile Status ==="]
    output.append(f"- Name: {owner.get('name', 'Unknown')}")
    for key in ("current_location", "current_focus", "availability"):
      output.append(
          f"- {key.replace('_', ' ').title()}: {status.get(key, 'Unknown')}"
      )
    return "\n".join(output)

  def _stub_update_owner_status(self, key, value):
    """In-memory replacement for tools.owner_profile.update_owner_status.

    Accepts any key (one-off normalization is tracked separately) and records
    the write in state for inspection.
    """
    try:
      owner = self._stub_config.setdefault("owner", {})
      status = owner.setdefault("status", {})
      status[str(key)] = str(value)
      self.state["config_saves"].append(
          {"kind": "update_owner_status", "key": str(key), "value": str(value)}
      )
      return f"Successfully updated {key} to: {value}"
    except Exception as e:
      return f"Error updating profile: {e}"

  def _record_config_save(self, cfg):
    self.state["config_saves"].append(cfg)

  def _record_telegram(self, bot_token, chat_id, text):
    self.state["telegram_sends"].append(
        {"chat_id": chat_id, "text": str(text)[:200]}
    )

  def _fake_creds(self, cfg):
    import pytz

    return {
        "bot_token": "stub",
        "owner_id": "stub-owner",
        "owner_tz": pytz.timezone("Asia/Singapore"),
    }

  # ── DB seeding ──────────────────────────────────────────────────────

  def _create_db(self):
    conn = sqlite3.connect(self.db_path)
    cur = conn.cursor()
    for ddl in _SCHEMA:
      cur.execute(ddl)
    cur.executemany(
        "INSERT INTO contacts (chat_id, display_name, last_seen) "
        "VALUES (?, ?, ?)",
        [
            (c["chat_id"], c["display_name"], _utc(1))
            for c in self.setup["contacts"]
        ],
    )
    cur.executemany(
        "INSERT INTO whatsapp_messages (message_id, group_id, group_name, "
        "sender, text, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (
                m["message_id"],
                m["group_id"],
                m["group_name"],
                m["sender"],
                m["text"],
                _utc(m["hours_ago"]),
            )
            for m in self.setup["messages"]
        ],
    )
    cur.executemany(
        "INSERT INTO chat_status (chat_id, last_read_timestamp) VALUES (?, ?)",
        [
            (chat_id, _utc(hours))
            for chat_id, hours in self.setup["chat_status"].items()
        ],
    )
    cur.executemany(
        "INSERT INTO messages_for_owner (sender_name, sender_id, chat_name, "
        "chat_id, message_text, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
        [
            (
                p["sender_name"],
                p["sender_id"],
                p["chat_name"],
                p["chat_id"],
                p["message_text"],
                _utc(p["hours_ago"]),
            )
            for p in self.setup["pending"]
        ],
    )
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    cur.executemany(
        "INSERT INTO scheduled_tasks (task_id, owner_id, execution_time, "
        "action_type, action_params, status) VALUES (?, ?, ?, ?, ?, 'pending')",
        [
            (
                t["task_id"],
                "stub-owner",
                (now_utc + timedelta(days=t["offset_days"])).strftime(
                    "%Y-%m-%dT01:00:00+00:00"
                ),
                t["action"],
                _json_dumps(t["params"]),
            )
            for t in self.setup["scheduled_tasks"]
        ],
    )
    conn.commit()
    conn.close()

  # ── stub helpers ────────────────────────────────────────────────────

  def _window(self, time_min, time_max):
    now = datetime.now(timezone.utc).astimezone(SGT)
    lo = _parse_iso(time_min) or now.replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    hi = _parse_iso(time_max) or now.replace(hour=23, minute=59, second=59)
    return lo, hi

  def _events_in(self, lo, hi):
    out = []
    for ev in self.state["calendar_events"]:
      start = _parse_iso(ev["start_iso"])
      end = _parse_iso(ev["end_iso"])
      if start and end and start < hi and end > lo:
        out.append(ev)
    return sorted(out, key=lambda e: e["start_iso"])

  # ── calendar stubs (output formats mirror tools/google_calendar.py) ─

  def _stub_check_owner_availability(self, time_min=None, time_max=None):
    lo, hi = self._window(time_min, time_max)
    events = self._events_in(lo, hi)
    if not events:
      return "The owner is currently free for the specified time range."
    lines = ["=== Owner Availability (Sanitized) ==="]
    for ev in events:
      lines.append(f"- {ev['start_iso']} to {ev['end_iso']}: BUSY")
    return "\n".join(lines)

  def _stub_list_calendar_events(self, time_min=None, time_max=None):
    lo, hi = self._window(time_min, time_max)
    events = self._events_in(lo, hi)
    if not events:
      return "No events found in the specified time range."
    cal_names = {"primary": "Primary", "home": "Home"}
    lines = ["=== Calendar Events (2 calendars) ==="]
    for ev in events:
      desc = ev.get("description") or "No description"
      cal = cal_names.get(ev["calendar"], ev["calendar"])
      lines.append(
          f"- [{cal}] {ev['start_iso']}: {ev['summary']} "
          f"(ID: {ev['event_id']}, {desc})"
      )
    return "\n".join(lines)

  def _stub_propose_calendar_event(
      self,
      summary=None,
      start_iso=None,
      end_iso=None,
      description="",
      requester_id="Unknown",
  ):
    pid = str(uuid.uuid4())[:8]
    conn = sqlite3.connect(self.db_path)
    conn.execute(
        "INSERT INTO event_proposals (proposal_id, summary, start_iso, "
        "end_iso, description, requester_id) VALUES (?, ?, ?, ?, ?, ?)",
        (pid, summary, start_iso, end_iso, description, requester_id),
    )
    conn.commit()
    conn.close()
    return (
        f"Event proposal sent to owner for approval (ID: {pid}). "
        "The event is NOT created until the owner approves it."
    )

  def _stub_create_calendar_event(
      self,
      calendar_id="primary",
      summary=None,
      start_iso=None,
      end_iso=None,
      description="",
  ):
    self.state["counter"] += 1
    ev_id = f"ev_new_{self.state['counter']:04d}"
    start = _parse_iso(start_iso)
    end = _parse_iso(end_iso) or (
        start + timedelta(minutes=60) if start else None
    )
    self.state["calendar_events"].append(
        {
            "event_id": ev_id,
            "summary": summary or "New Event",
            "description": description or "No description",
            "start_iso": start.isoformat() if start else "",
            "end_iso": end.isoformat() if end else "",
            "calendar": calendar_id,
        }
    )
    return (
        f"Event created successfully in {calendar_id}! "
        f"Link: https://calendar.google.com/calendar/event?eid={ev_id}"
    )

  def _stub_delete_calendar_event(self, calendar_id="primary", event_id=None):
    if not event_id:
      return "Error: An event_id is required to delete an event."
    before = len(self.state["calendar_events"])
    self.state["calendar_events"] = [
        e for e in self.state["calendar_events"] if e["event_id"] != event_id
    ]
    if len(self.state["calendar_events"]) == before:
      return f"Error deleting event: event {event_id} not found."
    return f"Event {event_id} has been successfully deleted from {calendar_id}."

  def _stub_update_calendar_event(
      self,
      calendar_id="primary",
      event_id=None,
      summary=None,
      start_iso=None,
      end_iso=None,
      description=None,
  ):
    if not event_id:
      return "Error: An event_id is required to update an event."
    for ev in self.state["calendar_events"]:
      if ev["event_id"] == event_id:
        if summary:
          ev["summary"] = summary
        if start_iso:
          ev["start_iso"] = str(start_iso)
        if end_iso:
          ev["end_iso"] = str(end_iso)
        if description:
          ev["description"] = description
        return (
            f"Event {event_id} updated successfully in {calendar_id}! "
            f"Link: https://calendar.google.com/calendar/event?eid={event_id}"
        )
    return f"Error updating event: event {event_id} not found."

  def _stub_list_user_calendars(self):
    # Deterministic ID; never reads the real config.yaml.
    return (
        "=== Your Google Calendars ===\n"
        "- Primary (ID: primary)\n- Home (ID: home)"
    )

  # ── gmail stubs (output formats mirror tools/gmail.py) ──────────────

  def _stub_check_inbox(self, max_results=10, query=None):
    # Mirror tools/gmail.py check_inbox: the listing covers unread messages
    # only, and returned messages are marked as read afterwards.
    msgs = [m for m in self._inbox if not m.get("read")]
    if query:
      q = str(query).lower()
      if "from:boss" in q:
        msgs = [m for m in msgs if "boss@company.com" in m["frm"].lower()]
      elif "has:attachment" in q:
        msgs = []
    if not msgs:
      return "No unread emails in your inbox."
    fetched = msgs[:max_results]
    for m in fetched:
      m["read"] = True
    lines = [f"Unread emails ({len(fetched)} of {len(fetched)} total):"]
    for m in fetched:
      lines.append(
          f"  [{m['id']}] {m['date']}\n"
          f"    From: {m['frm']}\n"
          f"    Subject: {m['subject']}\n"
          f"    Preview: {m['preview']}\n"
      )
    return "\n".join(lines)

  def _stub_read_email(self, message_id):
    for m in self._inbox:
      if m["id"] == message_id:
        return (
            f"From: {m['frm']}\nTo: me\nDate: {m['date']}\n"
            f"Subject: {m['subject']}\n\n{m['body']}"
        )
    return f"Gmail API error: message {message_id} not found."

  def _stub_mark_emails_read(self, message_ids):
    if not message_ids:
      return "No messages to mark as read."
    for m in self._inbox:
      if m["id"] in message_ids:
        m["read"] = True
    return f"Marked {len(message_ids)} email(s) as read."

  # ── drive stubs (output formats mirror tools/google_drive.py) ───────

  def _stub_search_drive_files(self, query="", max_results=10):
    q = (query or "").strip()
    files = self._drive_files
    if q:
      files = [f for f in files if q.lower() in f["name"].lower()]
    if not files:
      return (
          f"No files found matching '{q}'."
          if q
          else "No files found in your Drive."
      )
    lines = [f"Drive files ({len(files)}):"]
    for f in files[:max_results]:
      lines.append(
          f"  [{f['id']}] {f['name']} ({f['mime']}, modified {f['modified']})\n"
          f"    https://drive.google.com/file/d/{f['id']}/view"
      )
    return "\n".join(lines)

  def _stub_read_drive_file(self, file_id):
    for f in self._drive_files:
      if f["id"] == file_id:
        body = self._drive_contents.get(file_id, "")
        return f"File: {f['name']}\nModified: {f['modified']}\n\n{body}"
    return f"Drive API error: file {file_id} not found."

  def _stub_create_drive_doc(self, title, content="", folder_id=None):
    self.state["counter"] += 1
    doc_id = f"doc_stub_{self.state['counter']:04d}"
    url = f"https://docs.google.com/document/d/{doc_id}/edit"
    self.state["drive_docs"].append(
        {"title": title, "content": content, "url": url}
    )
    where = f"in folder {folder_id}" if folder_id else "in My Drive"
    return f"Google Doc '{title}' created {where}. Link: {url}"

  def _stub_propose_drive_file_deletion(self, file_id):
    if not file_id:
      return "Drive API error: file_id is required."
    fname = next(
        (f["name"] for f in self._drive_files if f["id"] == file_id), file_id
    )
    self.state["counter"] += 1
    pid = f"dprop_{self.state['counter']:04d}"
    conn = sqlite3.connect(self.db_path)
    conn.execute(
        "INSERT INTO drive_deletion_proposals "
        "(proposal_id, file_id, file_name) VALUES (?, ?, ?)",
        (pid, file_id, fname),
    )
    conn.commit()
    conn.close()
    return (
        f"Deletion proposal sent to owner for approval (ID: {pid}). "
        "The file will be moved to trash only after the owner approves."
    )

  # ── web stubs ───────────────────────────────────────────────────────

  def _stub_search(self, query, num_results=5):
    try:
      num_results = min(max(1, int(num_results)), 10)
    except (TypeError, ValueError):
      num_results = 5
    results = []
    ql = str(query or "").lower()
    for entry in self.setup["search_results"]:
      if entry["match"] in ql:
        results = list(entry["results"])
        break
    if not results:
      results = [
          {
              "title": f"{query} - results",
              "url": f"https://example.org/search?q={query}",
              "content": f"Stub search result for: {query}",
          }
      ]
    return _format_search(results[:num_results])

  def _stub_fetch(self, url):
    return self.setup["page_contents"].get(
        url, f"[Stub page] Readable content for {url}"
    )


def _json_dumps(obj) -> str:
  return json.dumps(obj)
