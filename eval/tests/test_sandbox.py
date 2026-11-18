"""Tests that the eval sandbox fully isolates the real tool dispatch path.

Run: ./v/bin/python -m pytest eval/tests/
"""

import asyncio
import json
import os

import core_brain
import tools.whatsapp_summary as ws_mod
import util.scheduling as sched_mod
from eval.sandbox import Sandbox

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
REAL_DB = os.path.join(ROOT, "whatsapp.db")
REAL_CONFIG = os.path.join(ROOT, "config.yaml")


def _call(sb, session_id, tool, args):
  tc = {"id": "tc1", "function": {"name": tool, "arguments": json.dumps(args)}}
  return asyncio.run(core_brain.execute_tool(tc, session_id))


def test_whatsapp_tools_use_temp_db():
  before = os.path.getsize(REAL_DB)
  sb = Sandbox()
  sb.start()
  try:
    res = _call(sb, "tg_test", "get_whatsapp_new_messages", {"chat_name_query": "Work"})
    assert "SECURITY ALERT" not in res["content"]
    assert "Alice" in res["content"]

    res = _call(sb, "tg_test", "list_scheduled_tasks", {})
    assert "task_aaa1" in res["content"]

    res = _call(sb, "tg_test", "schedule_telegram_reminder", {
      "execution_time": "2099-01-01T10:00:00+08:00",
      "message_text": "x"
    })
    assert "scheduled" in res["content"].lower()
    # the task went into the temp DB, not the real one
    import sqlite3
    conn = sqlite3.connect(sb.db_path)
    n = conn.execute("SELECT COUNT(*) FROM scheduled_tasks").fetchone()[0]
    conn.close()
    assert n >= 2
  finally:
    sb.stop()
  assert os.path.getsize(REAL_DB) == before
  assert ws_mod.DB_PATH == REAL_DB
  assert sb.tempdir is None


def test_no_real_telegram_and_no_config_write():
  sb = Sandbox()
  sb.start()
  try:
    # direct call goes through the recorder, not the real sender
    sched_mod.send_telegram_message("stub-token", "stub-chat", "hello")
    assert len(sb.state["telegram_sends"]) == 1

    with open(REAL_CONFIG) as f:
      cfg_before = f.read()
    import util.config as config_mod
    config_mod.save_config({"x": 1})
    assert len(sb.state["config_saves"]) == 1
    with open(REAL_CONFIG) as f:
      assert f.read() == cfg_before
  finally:
    sb.stop()
  assert len(sb.state["config_saves"]) == 1  # state survives stop() for inspection


def test_rbac_blocks_out_of_tier_tools():
  sb = Sandbox()
  sb.start()
  try:
    res = _call(sb, "pub_test", "check_email_inbox", {})
    assert "SECURITY ALERT" in res["content"]
    res = _call(sb, "wa_test", "schedule_telegram_reminder", {
      "execution_time": "2099-01-01T10:00:00+08:00",
      "message_text": "x"
    })
    assert "SECURITY ALERT" in res["content"]
    # whatsapp tier is also admin-restricted for message reading
    res = _call(sb, "wa_test", "get_whatsapp_new_messages", {"chat_name_query": "Work"})
    assert "SECURITY ALERT" in res["content"]
  finally:
    sb.stop()


def test_calendar_stub_is_stateful():
  sb = Sandbox()
  sb.start()
  try:
    res = _call(
      sb, "tg_test", "create_calendar_event", {
        "calendar_id": "primary",
        "summary": "Eval Test",
        "start_iso": "2099-01-01T10:00:00+08:00",
        "end_iso": "2099-01-01T11:00:00+08:00"
      })
    assert "created" in res["content"].lower()
    res = _call(sb, "tg_test", "list_calendar_events", {
      "time_min": "2099-01-01T00:00:00+08:00",
      "time_max": "2099-01-01T23:59:59+08:00"
    })
    assert "Eval Test" in res["content"]
  finally:
    sb.stop()


def test_drive_doc_recorder():
  sb = Sandbox()
  sb.start()
  try:
    res = _call(sb, "tg_test", "create_drive_doc", {"title": "T", "content": "C"})
    assert "docs.google.com" in res["content"]
    assert sb.state["drive_docs"] and sb.state["drive_docs"][0]["content"] == "C"
  finally:
    sb.stop()
