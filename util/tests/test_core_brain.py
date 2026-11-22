"""Tests for core_brain's chat request payload.

The inference engine (basalt) requires a model name in every chat
completion request. These tests guard the hardcoded model key so the
payload sent to /v1/chat/completions never regresses to a model-less
request.
"""

import asyncio
import copy
import json
from unittest.mock import MagicMock

import core_brain


def _fake_post(captured, responses):
  """Build a requests.post stand-in that captures each sent payload.

  Args:
    captured: list that receives a deep copy of each JSON body.
    responses: list of message dicts, one per POST (the last one is
      reused for any extra POSTs).
  """

  def fake_post(url, json=None, headers=None):
    captured.append(
        {"url": url, "json": copy.deepcopy(json), "headers": headers}
    )
    msg = responses.pop(0) if len(responses) > 1 else responses[0]
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "choices": [{"message": msg}],
        "timings": {},
    }
    return resp

  return fake_post


def test_payload_includes_basalt_model(monkeypatch):
  core_brain.sessions.clear()
  captured = []
  fake_post = _fake_post(captured, [{"role": "assistant", "content": "ok"}])
  monkeypatch.setattr(core_brain.requests, "post", fake_post)
  try:
    text, _pp, _tp = asyncio.run(
        core_brain.get_llm_response("pub_test", "hello")
    )
    assert text == "ok"
    assert len(captured) == 1
    assert captured[0]["url"].endswith("/v1/chat/completions")
    assert captured[0]["json"]["model"] == "basalt"
  finally:
    core_brain.sessions.clear()


def test_model_key_persists_after_tool_call_rounds(monkeypatch):
  core_brain.sessions.clear()
  tc = {
      "id": "tc1",
      "function": {
          "name": "calc",
          "arguments": json.dumps(
              {"operand1": 2, "operand2": 3, "operator": "add"}
          ),
      },
  }
  responses = [
      {"role": "assistant", "content": None, "tool_calls": [tc]},
      {"role": "assistant", "content": "done"},
  ]
  captured = []
  fake_post = _fake_post(captured, responses)
  monkeypatch.setattr(core_brain.requests, "post", fake_post)
  try:
    text, _pp, _tp = asyncio.run(
        core_brain.get_llm_response("pub_test", "2 + 3?")
    )
    assert text == "done"
    assert len(captured) == 2
    # model key must be present in every round, including the re-POST
    assert all(p["json"]["model"] == "basalt" for p in captured)
    # the tool result from round 1 is in the payload of round 2
    assert captured[1]["json"]["messages"][-1]["role"] == "tool"
    assert "5" in captured[1]["json"]["messages"][-1]["content"]
  finally:
    core_brain.sessions.clear()
