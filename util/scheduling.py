"""Scheduling tool handlers and helpers.

Pure helpers (validate_schedule_args, normalize_execution_time, flatten_schedule_params)
are testable in isolation with no side effects.
"""

import datetime
import html as html_mod
import json
import os
import sqlite3
import uuid

import pytz
import requests
from absl import logging
from croniter import croniter

import core_brain
import util.config as config

SCHEDULE_ACTION_MAP = {
  'schedule_telegram_reminder': 'send_telegram_reminder',
  'schedule_whatsapp_message': 'send_whatsapp_message',
  'schedule_whatsapp_summary': 'send_summary',
  'schedule_llm_task': 'llm_task',
}


def validate_schedule_args(args):
  """Validate scheduling arguments.

    Returns (execution_time, cron, error_msg).
    error_msg is non-None on validation failure.
    """
  execution_time = args.get('execution_time')
  if not execution_time:
    return None, None, "Error: execution_time is required. Cannot schedule a task with no time specified."

  cron = args.get('cron_expression')
  is_recurring = args.get('is_recurring', False)
  if is_recurring and not cron:
    return None, None, "Error: cron_expression is required for recurring tasks."
  if cron and not croniter.is_valid(str(cron)):
    return None, None, (f"Error: '{cron}' is not a valid cron expression "
                        "(5 fields expected, e.g. '0 22 * * *' for 10PM daily).")

  return execution_time, cron, None


def normalize_execution_time(execution_time):
  """Parse ISO time string, localize to SG if naive, convert to UTC.

    Returns (utc_iso_string, error_msg). error_msg is non-None on parse failure.
    """
  try:
    original_time = execution_time
    dt = datetime.datetime.fromisoformat(execution_time)
    if dt.tzinfo is None:
      dt = pytz.timezone('Asia/Singapore').localize(dt)
    utc_time = dt.astimezone(pytz.utc).isoformat()
    logging.info(f"Schedule: LLM sent '{original_time}', stored as UTC '{utc_time}'")
    return utc_time, None
  except (ValueError, TypeError) as e:
    logging.error(f"Error parsing execution_time {execution_time}: {e}")
    return None, (f"Error: could not parse execution_time '{execution_time}'. "
                  "Please provide a valid ISO timestamp (e.g., 2025-06-15T09:00:00).")


def compute_next_run_utc(cron, now_utc, tz_name='UTC'):
  """Compute the next fire time for a cron expression, as a UTC ISO string.

  Cron expressions from the schedule_* tools are authored in the owner's
  local timezone (e.g. '0 22 * * *' = 10PM daily local time). This helper
  interprets the cron in that timezone, then converts the result to UTC so
  DB comparisons stay consistent.

  Args:
    cron: standard cron expression string (e.g., '0 22 * * *').
    now_utc: aware datetime in UTC.
    tz_name: IANA timezone name to interpret the cron in (e.g., 'Asia/Singapore').

  Returns:
    UTC ISO datetime string for the next fire time.

  Raises:
    pytz.exceptions.UnknownTimeZoneError: if tz_name is not a valid IANA name.
    ValueError: if the cron expression is invalid.
  """
  tz = pytz.timezone(tz_name)
  now_local = now_utc.astimezone(tz)
  next_local = croniter(cron, now_local).get_next(datetime.datetime)
  if next_local.tzinfo is None:
    next_local = tz.localize(next_local)
  return next_local.astimezone(pytz.utc).isoformat()


# ── Retry ladder ──────────────────────────────────────────────────────

# A failed attempt retries FAST_RETRIES times at FAST_RETRY_DELAY, then SLOW_RETRIES
# times at SLOW_RETRY_DELAY. After that the occurrence is abandoned: a recurring task
# moves on to its next cron fire, a one-time task is marked 'failed'.
# Total attempts per occurrence: 1 scheduled + 3 fast + 6 slow = 10 (~6.5 hours).
FAST_RETRIES = 3
FAST_RETRY_DELAY = datetime.timedelta(minutes=10)
SLOW_RETRIES = 6
SLOW_RETRY_DELAY = datetime.timedelta(hours=1)
MAX_ATTEMPTS_PER_OCCURRENCE = 1 + FAST_RETRIES + SLOW_RETRIES

# Columns added to scheduled_tasks for retry bookkeeping. Kept in one place so the
# migration stays idempotent (this table has no CREATE TABLE in code; older DBs
# predate these fields).
TASK_SCHEMA_COLUMNS = [
  ('retry_count', 'INTEGER DEFAULT 0'),
  ('last_error', 'TEXT'),
  ('last_attempt_at', 'TEXT'),
]

# Errors that describe the task itself rather than the environment (broken params,
# unknown action, unparseable JSON). Retrying cannot fix them, so they skip the ladder.
FATAL_ERROR_TYPES = (json.JSONDecodeError, KeyError, TypeError, AttributeError, sqlite3.Error)

# Default window for a scheduled WhatsApp summary when the task has no timeframe_hours.
DEFAULT_SUMMARY_WINDOW_HOURS = 24
MAX_SUMMARY_WINDOW_HOURS = 24 * 7


def ensure_task_schema(db_path):
  """Add the retry bookkeeping columns to scheduled_tasks if they are missing.

  Safe to call repeatedly; existing values are left untouched and new rows get
  retry_count = 0.
  """
  conn = sqlite3.connect(db_path, timeout=10.0)
  try:
    existing = {row[1] for row in conn.execute("PRAGMA table_info(scheduled_tasks)")}
    for name, decl in TASK_SCHEMA_COLUMNS:
      if name not in existing:
        conn.execute(f"ALTER TABLE scheduled_tasks ADD COLUMN {name} {decl}")
        logging.info(f"Scheduler migration: added column {name} {decl}")
    conn.commit()
  finally:
    conn.close()


def describe_error(error):
  """Short 'ClassName: message' description of an exception, for logs and last_error."""
  return f"{type(error).__name__}: {error}"[:500]


def next_retry_delay(attempts_made):
  """Delay before the next attempt, or None to abandon the current occurrence.

  Args:
    attempts_made: attempts already spent on this occurrence (1 means the scheduled
      run itself failed and no retry has happened yet).
  """
  if attempts_made <= FAST_RETRIES:
    return FAST_RETRY_DELAY
  if attempts_made <= FAST_RETRIES + SLOW_RETRIES:
    return SLOW_RETRY_DELAY
  return None


def _next_cron_dt(cron, now_utc, owner_tz_name, task_id):
  """Next cron fire as an aware datetime, or None if the expression is unusable."""
  try:
    return datetime.datetime.fromisoformat(compute_next_run_utc(cron, now_utc, owner_tz_name))
  except (pytz.exceptions.UnknownTimeZoneError, ValueError) as e:
    logging.error(f"SCHEDULER task={task_id} cannot resolve cron {cron!r}: {describe_error(e)}", exc_info=True)
    return None


def _update_task(db_path, sql, params):
  """Run one UPDATE on scheduled_tasks and commit."""
  conn = sqlite3.connect(db_path, timeout=10.0)
  try:
    conn.execute(sql, params)
    conn.commit()
  finally:
    conn.close()


def record_task_failure(db_path, task_id, now_utc, error, owner_tz_name='UTC'):
  """Persist the outcome of a failed attempt so the task is tried again later.

  Recurring tasks always stay 'pending': they retry on the ladder and, once it is
  exhausted, advance to their next cron fire. One-time tasks retry on the ladder and
  are only marked 'failed' after it runs out. Fatal errors (bad params, unknown
  action, unparseable JSON) skip the ladder because a retry would fail identically.

  Never raises: a failure here must not stop the scheduler loop.
  """
  err_text = describe_error(error)
  fatal = isinstance(error, FATAL_ERROR_TYPES)
  conn = sqlite3.connect(db_path, timeout=10.0)
  try:
    row = conn.execute("SELECT cron_expression, action_type, retry_count FROM scheduled_tasks WHERE task_id = ?",
                       (task_id,)).fetchone()
  finally:
    conn.close()

  if row is None:
    logging.error(f"SCHEDULER task={task_id} FAILED {err_text} but its row is missing; nothing to update.")
    return

  cron, action, attempts = (row[0] or '').strip(), row[1], (row[2] or 0) + 1
  delay = None if fatal else next_retry_delay(attempts)
  reason = 'fatal error' if fatal else 'retry ladder exhausted'
  next_cron = _next_cron_dt(cron, now_utc, owner_tz_name, task_id) if cron else None
  stamp = now_utc.isoformat()

  try:
    if delay is not None:
      retry_at = now_utc + delay
      if next_cron and retry_at >= next_cron:
        # A retry would land at or after this task's own next scheduled fire, so
        # skip it and let the regular schedule take over (keeps fast crons sane).
        _update_task(
          db_path, "UPDATE scheduled_tasks SET execution_time = ?, retry_count = 0, last_error = ?, "
          "last_attempt_at = ?, status = 'pending' WHERE task_id = ?",
          (next_cron.isoformat(), err_text, stamp, task_id))
        logging.warning(
          f"SCHEDULER task={task_id} action={action} cron={cron!r} attempt={attempts}/"
          f"{MAX_ATTEMPTS_PER_OCCURRENCE} FAILED {err_text} -> retry at {retry_at.isoformat()} would collide "
          f"with the next scheduled run, skipping it (status=pending)")
        return
      _update_task(
        db_path, "UPDATE scheduled_tasks SET execution_time = ?, retry_count = ?, last_error = ?, "
        "last_attempt_at = ?, status = 'pending' WHERE task_id = ?",
        (retry_at.isoformat(), attempts, err_text, stamp, task_id))
      logging.warning(f"SCHEDULER task={task_id} action={action} cron={cron!r} attempt={attempts}/"
                      f"{MAX_ATTEMPTS_PER_OCCURRENCE} FAILED {err_text} -> retry at {retry_at.isoformat()} "
                      f"(status=pending)")
      return

    if next_cron:
      _update_task(
        db_path, "UPDATE scheduled_tasks SET execution_time = ?, retry_count = 0, last_error = ?, "
        "last_attempt_at = ?, status = 'pending' WHERE task_id = ?", (next_cron.isoformat(), err_text, stamp, task_id))
      logging.error(
        f"SCHEDULER task={task_id} action={action} cron={cron!r} attempt={attempts}/"
        f"{MAX_ATTEMPTS_PER_OCCURRENCE} FAILED {err_text} -> {reason}, abandoning this occurrence; "
        f"next attempt at {next_cron.isoformat()} (status=pending)",
        exc_info=True)
      return

    _update_task(
      db_path, "UPDATE scheduled_tasks SET status = 'failed', retry_count = ?, last_error = ?, "
      "last_attempt_at = ? WHERE task_id = ?", (attempts, err_text, stamp, task_id))
    logging.error(
      f"SCHEDULER task={task_id} action={action} attempt={attempts}/"
      f"{MAX_ATTEMPTS_PER_OCCURRENCE} FAILED {err_text} -> {reason}, giving up "
      f"(status=failed)",
      exc_info=True)
  except sqlite3.Error as e:
    logging.error(f"SCHEDULER task={task_id} could not record failure {err_text}: {describe_error(e)}", exc_info=True)


def record_task_success(db_path, task_id, now_utc, owner_tz_name='UTC'):
  """Record a successful run: recurring tasks advance, one-time tasks complete.

  Clears retry_count and last_error so the next occurrence starts from a clean slate.
  Never raises.
  """
  conn = sqlite3.connect(db_path, timeout=10.0)
  try:
    row = conn.execute("SELECT cron_expression, action_type, retry_count FROM scheduled_tasks WHERE task_id = ?",
                       (task_id,)).fetchone()
  finally:
    conn.close()

  if row is None:
    logging.error(f"SCHEDULER task={task_id} SUCCEEDED but its row is missing; nothing to update.")
    return

  cron, action, attempts = (row[0] or '').strip(), row[1], (row[2] or 0)
  if attempts:
    logging.info(f"SCHEDULER task={task_id} action={action} SUCCEEDED on attempt {attempts + 1} "
                 f"(after {attempts} retries)")
  stamp = now_utc.isoformat()

  try:
    if not cron:
      _update_task(
        db_path, "UPDATE scheduled_tasks SET status = 'completed', retry_count = 0, "
        "last_error = NULL, last_attempt_at = ? WHERE task_id = ?", (stamp, task_id))
      return

    next_cron = _next_cron_dt(cron, now_utc, owner_tz_name, task_id)
    if next_cron is None:
      # The action worked but the cron can no longer be parsed, so there is no way to
      # reschedule without spinning every 30s. Fail loudly and ask for a re-create.
      _update_task(db_path, "UPDATE scheduled_tasks SET status = 'failed', retry_count = 0, last_error = ? "
                   "WHERE task_id = ?", (f"invalid cron_expression {cron!r}; re-create this task", task_id))
      logging.error(f"SCHEDULER task={task_id} action={action} ran OK but cron {cron!r} is unusable "
                    f"-> status=failed; re-create the schedule")
      return

    _update_task(
      db_path, "UPDATE scheduled_tasks SET execution_time = ?, status = 'pending', retry_count = 0, "
      "last_error = NULL, last_attempt_at = ? WHERE task_id = ?", (next_cron.isoformat(), stamp, task_id))
  except sqlite3.Error as e:
    logging.error(f"SCHEDULER task={task_id} could not record success: {describe_error(e)}", exc_info=True)


def summary_window_hours(params):
  """Hours of history a scheduled summary should cover (default 24, capped at 1 week).

  Accepts whatever the LLM stored (int, numeric string) and falls back to the default
  rather than failing the whole task over a malformed hint.
  """
  raw = params.get('timeframe_hours')
  if raw is None:
    return DEFAULT_SUMMARY_WINDOW_HOURS
  try:
    hours = int(float(raw))
  except (TypeError, ValueError):
    logging.warning(f"Scheduler: invalid timeframe_hours {raw!r}, "
                    f"using {DEFAULT_SUMMARY_WINDOW_HOURS}h")
    return DEFAULT_SUMMARY_WINDOW_HOURS
  return max(1, min(hours, MAX_SUMMARY_WINDOW_HOURS))


def flatten_schedule_params(args):
  """Strip execution_time and cron_expression from args, return remaining as params."""
  return {k: v for k, v in args.items() if k not in ('execution_time', 'cron_expression')}


def insert_scheduled_task(db_path, task_id, owner_id, execution_time, action, params, cron):
  """Insert a scheduled task row into the DB."""
  conn = sqlite3.connect(db_path)
  cursor = conn.cursor()
  cursor.execute(
    "INSERT INTO scheduled_tasks (task_id, owner_id, execution_time, action_type, action_params, cron_expression, status) VALUES (?, ?, ?, ?, ?, ?, ?)",
    (task_id, owner_id, execution_time, action, json.dumps(params), cron, 'pending'),
  )
  conn.commit()
  conn.close()


def load_scheduling_credentials(cfg):
  """Load bot token, owner ID, and owner timezone from config/files.

    Args:
      cfg: dict loaded from config.load_config().

    Returns:
      dict with keys 'bot_token', 'owner_id', 'owner_tz'.

    Raises:
      RuntimeError: if credentials cannot be loaded or are misconfigured.
    """
  try:
    with open(os.path.join(core_brain.ROOT_DIR, 'token')) as f:
      bot_token = f.read().strip()
    owner = cfg.get('owner', {})
    owner_id = owner.get('owner_chat_id', owner.get('chat_id', ''))
    owner_tz = pytz.timezone(owner.get('timezone', 'UTC'))
  except (ImportError, FileNotFoundError) as e:
    logging.error(f"load_scheduling_credentials: failed to load credentials: {e}")
    raise RuntimeError(f"Cannot load scheduling credentials: {e}") from e
  except pytz.exceptions.UnknownTimeZoneError as e:
    logging.error(f"load_scheduling_credentials: unknown timezone: {e}")
    raise RuntimeError(f"Invalid timezone in config: {e}") from e

  if not owner_id:
    logging.error("load_scheduling_credentials: no owner_id configured")
    raise RuntimeError("No owner_chat_id configured")

  return {'bot_token': bot_token, 'owner_id': owner_id, 'owner_tz': owner_tz}


def format_execution_time_for_display(execution_time, owner_tz):
  """Convert a UTC ISO timestamp to a human-readable string in the owner's timezone.

    Args:
      execution_time: ISO format datetime string.
      owner_tz: a pytz timezone object.

    Returns:
      Formatted string like '2025-06-15 09:00 SGT', or the original string on failure.

    Raises:
      RuntimeError: if the time cannot be parsed or converted.
    """
  time_display = execution_time
  if execution_time:
    try:
      dt = datetime.datetime.fromisoformat(execution_time)
      time_display = dt.astimezone(owner_tz).strftime('%Y-%m-%d %H:%M %Z')
    except (ValueError, pytz.exceptions.UnknownTimeZoneError) as e:
      logging.error(f"format_execution_time_for_display: failed to convert time for display: {e}")
      raise RuntimeError(f"Cannot format execution time: {e}") from e
  return time_display


def build_detail_lines(action, params):
  """Build action-specific detail lines for a scheduling confirmation message.

    Args:
      action: the action type string.
      params: dict of action parameters.

    Returns:
      List of formatted strings (may be empty).
    """
  detail_lines = []
  if action == 'send_whatsapp_message':
    recipients = params.get('recipients', []) or [params.get('chat_id', 'Unknown')]
    detail_lines.append(f"To: {', '.join(recipients)}")
    detail_lines.append(f"Message: {params.get('message_text', '(empty)')}")
  elif action == 'send_telegram_reminder':
    detail_lines.append(f"Reminder: {params.get('message_text', '(empty)')}")
  elif action == 'send_summary':
    detail_lines.append(f"Group: {params.get('group', 'Unknown')}")
    detail_lines.append(f"Window: {summary_window_hours(params)}h of history")
  elif action == 'llm_task':
    detail_lines.append(f"Task: {params.get('prompt', '(empty)')}")
  return detail_lines


def build_confirmation_message(task_id, action, params, time_display, cron):
  """Assemble the full HTML confirmation message text.

    Args:
      task_id: the scheduled task ID.
      action: the action type string.
      params: dict of action parameters.
      time_display: pre-formatted human-readable time string.
      cron: cron expression string or None.

    Returns:
      The complete HTML-formatted message string.
    """
  detail_lines = build_detail_lines(action, params)
  cron_display = f"\nRecurrence: {cron}" if cron else ""
  return (f"<b>📅 Task Scheduled</b>\n\n"
          f"ID: {task_id}\n"
          f"Action: {action}\n"
          f"Time: {time_display}{cron_display}\n\n" + "\n".join(f"{html_mod.escape(line)}" for line in detail_lines))


def send_telegram_message(bot_token, chat_id, text):
  """Send a message via the Telegram Bot API.

    Args:
      bot_token: Telegram bot token.
      chat_id: target chat ID.
      text: message text (HTML format).

    Raises:
      RuntimeError: if the API request fails.
    """
  try:
    response = requests.post(
      f"https://api.telegram.org/bot{bot_token}/sendMessage",
      json={
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
      },
    )
    response.raise_for_status()
  except requests.exceptions.RequestException as e:
    logging.error(f"send_telegram_message: Telegram API error: {e}")
    raise RuntimeError(f"Failed to send confirmation notification: {e}") from e


def send_scheduling_confirmation(task_id, action, params, execution_time, cron):
  """Send a Telegram notification confirming the scheduled task details."""
  cfg = config.load_config()
  creds = load_scheduling_credentials(cfg)
  time_display = format_execution_time_for_display(execution_time, creds['owner_tz'])
  text = build_confirmation_message(task_id, action, params, time_display, cron)
  send_telegram_message(creds['bot_token'], creds['owner_id'], text)


def handle_schedule_task(tool_name, args, session_id, db_path):
  """Handle the 4 schedule_* tools.

    Returns a result string on success/error, or None if tool_name is not a scheduling tool.
    """
  if tool_name not in SCHEDULE_ACTION_MAP:
    return None

  action = SCHEDULE_ACTION_MAP[tool_name]
  execution_time, cron, error_msg = validate_schedule_args(args)
  if error_msg:
    return error_msg

  utc_time, parse_error = normalize_execution_time(execution_time)
  if parse_error:
    return parse_error

  params = flatten_schedule_params(args)
  task_id = str(uuid.uuid4())[:8]

  try:
    insert_scheduled_task(db_path, task_id, session_id, utc_time, action, params, cron)
  except (sqlite3.Error, RuntimeError) as e:
    logging.error(f"handle_schedule_task: failed to insert task {task_id}: {e}")
    return f"Error: failed to schedule task: {e}"

  try:
    send_scheduling_confirmation(task_id, action, params, utc_time, cron)
  except RuntimeError as e:
    return f"Task scheduled (ID: {task_id}) but failed to send confirmation: {e}"

  return f"Task scheduled successfully (ID: {task_id})."


def handle_list_scheduled_tasks(db_path):
  """Handle list_scheduled_tasks.

    Returns a formatted string of pending tasks.
    """
  conn = sqlite3.connect(db_path)
  cursor = conn.cursor()
  cursor.execute(
    "SELECT task_id, execution_time, action_type, action_params FROM scheduled_tasks WHERE status = 'pending'")
  tasks = cursor.fetchall()
  conn.close()

  failed = _list_failed_tasks(db_path)
  if not tasks:
    output = ["No pending scheduled tasks found."]
  else:
    output = ["Upcoming Scheduled Tasks:"]
    output.extend(f"- {t[0]}: {t[1]} | Action: {t[2]} | Params: {t[3]}" for t in tasks)

  if failed:
    output.append("")
    output.append("Failed tasks (stopped running - re-create or fix these):")
    output.extend(failed)
  return "\n".join(output)


def _list_failed_tasks(db_path, limit=10):
  """Describe recently failed tasks. Returns [] on DBs that predate the retry columns."""
  try:
    conn = sqlite3.connect(db_path, timeout=10.0)
    try:
      rows = conn.execute(
        "SELECT task_id, action_type, cron_expression, last_error FROM scheduled_tasks "
        "WHERE status = 'failed' ORDER BY last_attempt_at DESC LIMIT ?", (limit,)).fetchall()
    finally:
      conn.close()
  except sqlite3.Error as e:
    logging.info(f"handle_list_scheduled_tasks: no failed-task detail available: {e}")
    return []
  return [
    f"- {r[0]} | Action: {r[1]}" + (f" | Cron: {r[2]}" if r[2] else "") + f" | Error: {r[3] or 'unknown'}" for r in rows
  ]


def handle_cancel_scheduled_task(args, db_path):
  """Handle cancel_scheduled_task.

    Returns a confirmation string.
    """
  task_id = args.get('task_id')
  conn = sqlite3.connect(db_path)
  cursor = conn.cursor()
  cursor.execute("UPDATE scheduled_tasks SET status = 'cancelled' WHERE task_id = ?", (task_id,))
  conn.commit()
  conn.close()
  return f"Task {task_id} has been cancelled."
