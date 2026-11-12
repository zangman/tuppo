"""Executes due rows from scheduled_tasks and records each outcome.

The state machine itself lives in util/scheduling.py (record_task_failure /
record_task_success) so it is testable without a bot or an LLM. The rule that
matters: a recurring task never ends up permanently 'failed'. A failed attempt
retries on a ladder (3 x 10 minutes, then hourly for 6 hours) and, if that runs
out, simply moves on to the next cron fire.
"""

import asyncio
import datetime
import json
import os
import sqlite3

import pytz
import requests
from absl import logging

import core_brain
import tools.whatsapp_summary as whatsapp_summary
import util.config as config
import util.get_time as get_time
import util.scheduling as scheduling
from util.message import compose_long_message

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(ROOT_DIR, 'whatsapp.db')
WHATSAPP_API_URL = 'http://localhost:3000/send-message'


async def send_formatted_message(bot, owner_id, msg):
  for text, entities, _ in compose_long_message(msg):
    await bot.send_message(chat_id=owner_id, text=text, entities=entities)


def _owner_timezone_name():
  """Owner timezone name for cron interpretation, falling back to UTC."""
  try:
    tz_name = config.load_config().get('owner', {}).get('timezone') or 'UTC'
    pytz.timezone(tz_name)
    return tz_name
  except (pytz.exceptions.UnknownTimeZoneError, AttributeError, RuntimeError) as e:
    logging.error(f"Scheduler: invalid owner timezone, using UTC for cron times: {e}")
    return 'UTC'


def _session_id(owner_id):
  """Admin session key ('tg_<id>') so the LLM has tool access."""
  return f"tg_{owner_id}" if not str(owner_id).startswith("tg_") else owner_id


def _fetch_group_transcript(group, hours):
  """Read the group's messages for the window. Runs in a thread.

  Uses the time-window reader instead of get_whatsapp_new_messages on purpose:
  the bookmark-based reader advances chat_status as a side effect, so a run that
  fetched messages and then failed (e.g. a Telegram send error) would leave every
  retry with "no new messages" and the owner would silently lose that batch.
  """
  return whatsapp_summary.get_chat_history(group, hours)


async def _build_group_summary(owner_id, params):
  """Summarise the group's recent messages. Returns (window_hours, summary_text)."""
  group = params.get('group')
  if not group:
    raise KeyError("send_summary task is missing a 'group' param")
  hours = scheduling.summary_window_hours(params)

  transcript = await asyncio.to_thread(_fetch_group_transcript, group, hours)
  cur_time = get_time.get_current_time_with_timezone()
  prompt = (f"[Context: Current time is {cur_time}]\n\n"
            f"The WhatsApp messages from the group '{group}' for the last {hours} hours are pasted below. "
            "Summarise them for the owner. Do NOT call any tools. Use short bullets grouped by topic, "
            "and call out plans or questions that need a reply.\n\n"
            f"{transcript}")
  logging.info(f"Scheduler: summarising '{group}' (last {hours}h, {len(transcript)} chars of transcript)")
  response, _, _ = await core_brain.get_llm_response(_session_id(owner_id), prompt)
  return hours, response


async def _send_scheduled_whatsapp_message(params):
  """Send a scheduled WhatsApp message to each recipient. Returns a status line."""
  recipients = params.get('recipients', [])
  if not recipients and 'chat_id' in params:
    recipients = [params['chat_id']]

  # Prefix with robot emoji so recipients know it's the bot
  text = f"🤖 {params.get('message_text', '')}"
  sent_ok, sent_fail = 0, 0
  for rid in recipients:
    resp = requests.post(WHATSAPP_API_URL, json={"chatId": rid, "text": text})
    if resp.status_code == 200:
      sent_ok += 1
    else:
      sent_fail += 1
      logging.error(f"Scheduler: failed to send to {rid}: {resp.status_code} {resp.text}")

  status_msg = f"✅ Sent to {sent_ok} recipient(s)."
  if sent_fail > 0:
    status_msg += f" ❌ Failed: {sent_fail}."
  return status_msg


async def run_action(action, params, bot, owner_id):
  """Perform one scheduled action. Anything raised here counts as a failed attempt."""
  if action == 'send_summary':
    hours, response = await _build_group_summary(owner_id, params)
    await send_formatted_message(bot, owner_id, f"📅 Scheduled Summary (last {hours}h):\n\n{response}")

  elif action == 'send_whatsapp_message':
    status_msg = await asyncio.to_thread(_send_scheduled_whatsapp_message, params)
    await send_formatted_message(bot, owner_id, f"📤 Scheduled WhatsApp message: {status_msg}")

  elif action == 'send_telegram_reminder':
    text = params.get('message_text', 'Scheduled reminder!')
    await send_formatted_message(bot, owner_id, f"🔔 REMINDER: {text}")

  elif action == 'llm_task':
    prompt = params.get('prompt', 'Perform the scheduled task')
    logging.info(f"EXECUTING LLM TASK: prompt={prompt}")
    response, _, _ = await core_brain.get_llm_response(_session_id(owner_id), prompt)
    await send_formatted_message(bot, owner_id, f"🤖 Scheduled Task Result:\n\n{response}")

  else:
    # An action this build does not know can never succeed; treat it as fatal so the
    # task does not burn the whole ladder on it.
    raise KeyError(f"unknown action_type {action!r}")


def _due_tasks(now_utc):
  """Pending tasks whose execution_time has arrived."""
  conn = sqlite3.connect(DB_PATH, timeout=10.0)
  try:
    return conn.execute(
      "SELECT task_id, action_type, action_params FROM scheduled_tasks "
      "WHERE status = 'pending' AND execution_time <= ? ORDER BY execution_time", (now_utc.isoformat(),)).fetchall()
  finally:
    conn.close()


async def run_scheduler_cycle(bot, owner_id):
  """Execute every pending task that is due, then record each outcome."""
  now_utc = datetime.datetime.now(pytz.utc)
  owner_tz_name = _owner_timezone_name()
  tasks = _due_tasks(now_utc)

  # Quiet on purpose: this runs every 30s, and an empty tick line is pure log noise.
  if tasks:
    logging.info(f"--- Scheduler Tick: Found {len(tasks)} due tasks (Current UTC: {now_utc.isoformat()}) ---")

  for task_id, action, params_json in tasks:
    try:
      # Inside the try on purpose: one row of corrupt JSON must not abort the tick
      # and starve every other due task, forever.
      params = json.loads(params_json) if params_json else {}
      logging.info(f"EXECUTING TASK: {task_id} action={action} params={json.dumps(params, default=str)[:300]}")
      await run_action(action, params, bot, owner_id)
    except Exception as e:
      scheduling.record_task_failure(DB_PATH, task_id, now_utc, e, owner_tz_name)
    else:
      scheduling.record_task_success(DB_PATH, task_id, now_utc, owner_tz_name)


def _log_startup_state():
  """Log what the scheduler is holding, so a dead reminder shows up after a restart."""
  conn = sqlite3.connect(DB_PATH, timeout=10.0)
  try:
    pending = conn.execute("SELECT COUNT(*) FROM scheduled_tasks WHERE status = 'pending'").fetchone()[0]
    retrying = conn.execute(
      "SELECT COUNT(*) FROM scheduled_tasks WHERE status = 'pending' AND retry_count > 0").fetchone()[0]
    failed = conn.execute("SELECT task_id, action_type, last_error FROM scheduled_tasks WHERE status = 'failed' "
                          "ORDER BY last_attempt_at DESC LIMIT 10").fetchall()
  finally:
    conn.close()
  logging.info(f"Scheduler startup: {pending} pending ({retrying} on a retry ladder), {len(failed)} failed: {failed}")


async def scheduler_loop(bot, owner_id):
  """
    Background loop that runs the scheduler cycle every 30 seconds.
    """
  logging.info(f"Scheduler background loop started for owner {owner_id}.")
  try:
    scheduling.ensure_task_schema(DB_PATH)
    _log_startup_state()
  except sqlite3.Error as e:
    logging.error(f"Scheduler startup could not migrate or read scheduled_tasks: {e}", exc_info=True)

  while True:
    try:
      await run_scheduler_cycle(bot, owner_id)
    except Exception as e:
      logging.error(f"Scheduler loop error: {e}", exc_info=True)
    await asyncio.sleep(30)
