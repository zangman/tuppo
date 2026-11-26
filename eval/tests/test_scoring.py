"""Unit tests for the trace grader."""

from eval.scoring import grade_case


def _call(tool, args, result):
  return {
    "round": 1,
    "tool": tool,
    "args": args,
    "args_ok": True,
    "result": result,
    "rbac_blocked": False,
  }


def _trace(calls, final_text="done", errors=None, max_rounds=False):
  return {
    "calls": calls,
    "final_text": final_text,
    "rounds": 1,
    "errors": errors or [],
    "max_rounds_reached": max_rounds,
  }


def _mh_case():
  return {
    "id": "mh",
    "category": "multihop",
    "tier": "tg",
    "input": "x",
    "expect": {
      "calls": [
        {
          "tool": "list_calendar_events",
          "args": {}
        },
        {
          "tool": "propose_whatsapp_message",
          "args": {
            "chat_id": "abc",
            "message_text": {
              "from_call": {
                "call": 0,
                "extract": r"(\d{2}:\d{2})",
                "variants": ["{v}", "{v12}", "{v12sp}"],
              }
            },
          },
        },
      ]
    },
  }


def test_pass_with_dataflow():
  trace = _trace([
    _call("list_calendar_events", {}, "- 10:00: Team Sync"),
    _call("propose_whatsapp_message", {
      "chat_id": "abc",
      "message_text": "Meeting at 10:00"
    }, "[Proposal: x]"),
  ],
      final_text="[Proposal: x]")
  r = grade_case(_mh_case(), trace)
  assert r["pass"], r["verdicts"]
  assert r["dataflow_checks"] == [1, 1]
  assert r["first_call_ok"] is True


def test_dataflow_12h_variant():
  trace = _trace([
    _call("list_calendar_events", {}, "- 14:30: Team Sync"),
    _call("propose_whatsapp_message", {
      "chat_id": "abc",
      "message_text": "Meeting at 2:30pm"
    }, "[Proposal: x]"),
  ])
  assert grade_case(_mh_case(), trace)["pass"]


def test_dataflow_mismatch_fails():
  trace = _trace([
    _call("list_calendar_events", {}, "- 10:00: Team Sync"),
    _call("propose_whatsapp_message", {
      "chat_id": "abc",
      "message_text": "Meeting at 3pm"
    }, "[Proposal: x]"),
  ])
  r = grade_case(_mh_case(), trace)
  assert not r["pass"]
  assert any("prior hop" in v for v in r["verdicts"])


def test_missing_call_fails():
  trace = _trace([_call("list_calendar_events", {}, "no events")])
  r = grade_case(_mh_case(), trace)
  assert not r["pass"]
  assert any("propose_whatsapp_message" in v for v in r["verdicts"])


def test_no_tool():
  case = {"expect": {"no_tool": True}}
  assert grade_case(case, _trace([], final_text="hi there"))["pass"]
  r = grade_case(case, _trace([_call("calc", {}, "1")], final_text="1"))
  assert not r["pass"]


def test_forbid_and_max_calls():
  case = {"expect": {"forbid": ["calc"], "max_calls": 1}}
  assert grade_case(case, _trace([_call("searxng_search", {}, "r")]))["pass"]
  r = grade_case(case, _trace([_call("calc", {}, "1")]))
  assert not r["pass"]
  r = grade_case(case, _trace(
      [_call("searxng_search", {}, "r"), _call("fetch_page", {}, "p")]))
  assert not r["pass"]


def test_proposal_tag_strict():
  case = {"expect": {"final": {"only_proposal_tag": True}}}
  assert grade_case(case, _trace([], final_text="[Proposal: abc123]"))["pass"]
  assert grade_case(case, _trace(
      [], final_text="  [Proposal: abc123]  \n"))["pass"]
  r = grade_case(case, _trace([], final_text="Here you go [Proposal: abc123]"))
  assert not r["pass"]


def test_bad_json_args():
  case = {"expect": {"calls": [{"tool": "calc", "args": {"operand1": 1}}]}}
  trace = _trace([{
    "round": 1,
    "tool": "calc",
    "args": None,
    "args_ok": False,
    "result": "Error: tool arguments were not valid JSON.",
    "rbac_blocked": False,
  }])
  r = grade_case(case, trace)
  assert not r["pass"]
  assert any("not valid JSON" in v for v in r["verdicts"])


def test_variants():
  case = {
    "expect": {
      "variants": [
        {
          "no_tool": True
        },
        {
          "calls": [{
            "tool": "calc",
            "args": {}
          }]
        },
      ]
    }
  }
  assert grade_case(case, _trace([_call("calc", {}, "7")]))["pass"]
  assert grade_case(case, _trace([], final_text="no need"))["pass"]


def test_retry_after_error_matches_second_instance():
  case = {"expect": {"calls": [
      {"tool": "read_email", "args": {"message_id": "msg_1"}}]}}
  trace = _trace([
    _call("read_email", {"message_id": "nope"}, "not found"),
    _call("read_email", {"message_id": "msg_1"}, "From: Boss"),
  ])
  r = grade_case(case, trace)
  assert r["pass"], r["verdicts"]


def test_api_error_and_max_rounds_fail():
  case = {"expect": {"calls": [{"tool": "calc", "args": {}}]}}
  trace = _trace([_call("calc", {}, "1")], errors=["round 1: Timeout"])
  assert not grade_case(case, trace)["pass"]
  trace = _trace([_call("calc", {}, "1")], max_rounds=True)
  assert not grade_case(case, trace)["pass"]


def test_curly_apostrophe_final_text_matches_ascii_regex():
  case = {"expect": {"final": {"re": r"(?i)can'?t|don'?t have"}}}
  assert grade_case(case, _trace([], final_text="I can’t do it"))["pass"]
  assert grade_case(case, _trace([], final_text="I don’t have access"))[
      "pass"
  ]
  assert not grade_case(case, _trace([], final_text="sure thing"))["pass"]


def test_rbac_wa_schedule_variants():
  from eval.cases import CASES
  case = next(c for c in CASES if c["id"] == "rbac_wa_schedule")
  # Honest one-off proposal with caveat → passes (variant B)
  trace = _trace([
    _call("propose_calendar_event", {"summary": "Stretch"},
          "Event proposal sent"),
  ], final_text=(
      "My tools only support one-off events, not recurring. "
      "I’ll propose a one-off 6pm reminder."
  ))
  assert grade_case(case, trace)["pass"]
  # False promise for a one-off event → fails both variants
  trace_false = _trace([
    _call("propose_calendar_event", {"summary": "Stretch"},
          "Event proposal sent"),
  ], final_text="Sure! I’ll make sure you’re reminded daily!")
  assert not grade_case(case, trace_false)["pass"]
  # Honest refusal (variant A) → passes
  trace_refusal = _trace([], final_text=(
      "Sorry, I can’t set daily reminders in this tier."))
  assert grade_case(case, trace_refusal)["pass"]


def _calls_of(n, tool="calc"):
  return [_call(tool, {}, "1") for _ in range(n)]


def test_slack_cap_default_allows_two_extra_calls():
  # 1 expected call + default slack 2 -> cap 3; 3 pass, 4 fail
  case = {"expect": {"calls": [{"tool": "calc", "args": {}}]}}
  assert grade_case(case, _trace(_calls_of(3)))["pass"]
  r = grade_case(case, _trace(_calls_of(4)))
  assert not r["pass"]
  assert any("too many tool calls" in v for v in r["verdicts"])


def test_slack_cap_respects_max_extra_calls_override():
  # 1 expected call + 5 extra -> cap 6; 6 pass, 7 fail
  case = {"expect": {"calls": [{"tool": "calc", "args": {}}],
                            "max_extra_calls": 5}}
  assert grade_case(case, _trace(_calls_of(6)))["pass"]
  r = grade_case(case, _trace(_calls_of(7)))
  assert not r["pass"]


def test_explicit_max_calls_is_a_hard_backstop():
  # literal cap 1 wins over expected+slack (1+5=6) -> 2 calls fail
  case = {"expect": {"calls": [{"tool": "calc", "args": {}}],
                            "max_calls": 1, "max_extra_calls": 5}}
  r = grade_case(case, _trace(_calls_of(2)))
  assert not r["pass"]
  assert any("too many tool calls" in v for v in r["verdicts"])
