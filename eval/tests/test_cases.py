"""Consistency checks for the calc-category eval cases in eval.cases.

Each calc case pins the operands and operator of its calc call(s), so the
expected answer is fully determined by the catalog. These tests simulate the
pinned arguments through tools.calc.do_calc and check the case's final regex
against the computed answer — a catalog typo (wrong operand, wrong regex)
fails the test at import time instead of silently mis-grading models at eval
time.
"""

import re

from eval.cases import get_cases
from tools.calc import do_calc
from tools.tool_definitions import PUBLIC_TOOLS


def _calc_cases():
  return get_cases(case_tags=["calc"])


def _compute_call(call):
  args = call["args"]
  assert call["tool"] == "calc"
  assert args, "expected calc call has no pinned args"
  return do_calc(args["operand1"], args["operand2"], args["operator"])


def test_calc_case_ids_are_unique():
  ids = [case["id"] for case in _calc_cases()]
  assert len(ids) == len(set(ids)), f"duplicate calc case ids: {ids}"


def test_calc_final_regex_matches_computed_answer():
  for case in _calc_cases():
    calls = case["expect"]["calls"]
    assert calls, f"{case['id']}: no calc call expected"
    final_re = case["expect"]["final"]["re"]
    computed = _compute_call(calls[-1])
    assert re.search(final_re, str(computed)), (
        f"{case['id']}: final regex /{final_re}/ does not match "
        f"computed answer {computed!r}"
    )


def test_calc_chained_operands_match_prior_result():
  """In a multi-step calc chain, each call's pinned operand1 is the prior result."""
  for case in _calc_cases():
    calls = case["expect"]["calls"]
    for i in range(1, len(calls)):
      prior = _compute_call(calls[i - 1])
      pinned = calls[i]["args"]["operand1"]
      assert pinned == prior, (
          f"{case['id']}: call {i + 1} pins operand1={pinned!r} but "
          f"call {i} computes {prior!r}"
      )


def test_email_check_cases_allow_mark_emails_read():
  """check_email_inbox auto-marks fetched messages read, so the mail-read
  behavior is expected — it must not be forbidden by the eval cases."""
  cases = {case["id"]: case for case in get_cases(case_tags=["email"])}
  for case_id in ("email_inbox", "email_read"):
    forbidden = cases[case_id]["expect"].get("forbid", [])
    assert "mark_emails_read" not in forbidden, (
        f"{case_id} must not forbid mark_emails_read"
    )


def test_calc_tool_description_forces_tool_use():
  """The calc tool description must require its use.

  The cases pin the model to calling calc, so the description — the only
  contract the model sees — must tell it to use the tool rather than
  answer arithmetic in its head.
  """
  calc = next(t for t in PUBLIC_TOOLS if t["function"]["name"] == "calc")
  desc = calc["function"]["description"].lower()
  assert "tool" in desc, "calc description mentions the tool"
  assert "must use" in desc or "always" in desc, (
      f"calc description must tell models to use the tool: {desc!r}"
  )
