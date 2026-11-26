"""Graders for eval case traces.

A trace (produced by eval.runner) is a dict:
  calls: [{round, tool, args (dict|None), args_ok, result, rbac_blocked}]
  final_text: str|None
  rounds: int
  errors: [str]
  max_rounds_reached: bool

grading a case returns:
  pass: bool
  verdicts: [str]            (empty when passing)
  first_call_ok: bool|None   (correct first tool, if an expected call exists)
  arg_checks: [passed, total]
  dataflow_checks: [passed, total]
"""

import re

from croniter import croniter

PROPOSAL_TAG_RE = re.compile(r"^\s*\[Proposal: [^\]\n]+\]\s*$")

# Slack allowed beyond the number of expected calls before a case fails with
# "too many tool calls". A case may override it with "max_extra_calls"; if
# "max_calls" is present it acts as a hard backstop (effective cap is the
# lower of the two).
DEFAULT_EXTRA_CALLS = 2


def _effective_cap(exp):
  """Return the effective tool-call cap for an expect block, or None."""
  expected = exp.get("calls") or []
  slack = exp.get("max_extra_calls", DEFAULT_EXTRA_CALLS)
  cap = len(expected) + slack
  if "max_calls" in exp:
    cap = min(cap, exp["max_calls"])
  return cap


def _is_num(v):
  return isinstance(v, (int, float)) and not isinstance(v, bool)


def _time_variants(v: str) -> set:
  """Case variants of a time string: '10:00' -> {'10:00', '10am', '10 am', ...}."""
  out = {v}
  m = re.fullmatch(r"(\d{2}):(\d{2})", v)
  if m:
    h, mm = int(m.group(1)), m.group(2)
    if 0 <= h <= 23:
      if h % 24 == 12:
        base = "12"
      elif h > 12:
        base = str(h - 12)
      else:
        base = str(h or 12)
      suf = "pm" if h >= 12 else "am"
      if mm == "00":
        out.add(f"{base}{suf}")
        out.add(f"{base} {suf}")
      else:
        out.add(f"{base}:{mm}{suf}")
        out.add(f"{base}:{mm} {suf}")
  return out


def _match_item(item, want) -> bool:
  if item == want:
    return True
  return isinstance(want, str) and isinstance(item, str) and want in item


def _eval_single_check(kind, value, name, args) -> tuple:
  """Evaluate one named check (no metrics). Returns (ok, detail)."""
  present = name in args and args.get(name) is not None
  if kind == "present":
    return (True, "") if present else (False, f"{name} missing")
  if kind == "absent":
    return (True, "") if not present else (False, f"{name} should be absent, got {args.get(name)!r}")
  if kind == "not_contains":
    if not present:
      return True, ""
    if str(value).lower() in str(args[name]).lower():
      return False, f"{name} must not contain {value!r} (got {str(args[name])[:80]!r})"
    return True, ""
  if not present:
    return False, f"{name} missing"
  actual = args[name]
  if kind == "eq":
    if actual == value or (_is_num(actual) and _is_num(value) and float(actual) == float(value)):
      return True, ""
    return False, f"{name} expected {value!r}, got {actual!r}"
  if kind == "re":
    if re.search(str(value), str(actual)):
      return True, ""
    return False, f"{name} expected match /{value}/, got {str(actual)[:80]!r}"
  if kind == "contains":
    if str(value).lower() in str(actual).lower():
      return True, ""
    return False, f"{name} expected to contain {value!r}, got {str(actual)[:80]!r}"
  if kind == "in":
    if actual in value:
      return True, ""
    return False, f"{name} expected one of {value!r}, got {actual!r}"
  if kind == "type":
    types = {
      "number": lambda v: _is_num(v),
      "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
      "string": lambda v: isinstance(v, str),
      "array": lambda v: isinstance(v, list),
      "object": lambda v: isinstance(v, dict),
      "boolean": lambda v: isinstance(v, bool),
    }
    if types.get(str(value), lambda v: False)(actual):
      return True, ""
    return False, f"{name} expected type {value}, got {type(actual).__name__}"
  if kind in ("gte", "lte"):
    if not _is_num(actual):
      return False, f"{name} expected number for {kind}, got {actual!r}"
    ok = actual >= value if kind == "gte" else actual <= value
    return (True, "") if ok else (False, f"{name} expected {kind} {value}, got {actual!r}")
  if kind == "list_contains":
    if not isinstance(actual, list):
      return False, f"{name} expected list, got {type(actual).__name__}"
    if any(_match_item(item, value) for item in actual):
      return True, ""
    return False, f"{name} expected to contain {value!r}, got {actual!r}"
  if kind == "valid_cron":
    if isinstance(actual, str) and croniter.is_valid(actual):
      return True, ""
    return False, f"{name} expected valid cron expression, got {actual!r}"
  return False, f"unknown check kind {kind!r}"


def _run_spec(value, name, args, ctx, collect) -> tuple:
  """Check spec for one arg name.

  spec shapes:
    plain value            -> equality
    dict of named checks   -> AND of checks
    list of specs          -> AND of sub-specs
    {"or": [spec, ...]}    -> OR of sub-specs (counted as one check)
  """
  if isinstance(value, list):
    ok = True
    details = []
    for sub in value:
      sub_ok, sub_detail = _run_spec(sub, name, args, ctx, collect)
      ok = ok and sub_ok
      if sub_detail:
        details.append(sub_detail)
    return ok, "; ".join(details)
  if isinstance(value, dict):
    if "or" in value:
      alt_ok = False
      for sub in value["or"]:
        sub_ok, _ = _run_spec(sub, name, args, ctx, collect=False)
        alt_ok = alt_ok or sub_ok
      if collect:
        ctx["arg"][1] += 1
        if alt_ok:
          ctx["arg"][0] += 1
      if alt_ok:
        return True, ""
      return False, f"{name}: no 'or' alternative matched {value['or']!r} for {args.get(name)!r}"
    # dict: one or more named checks (AND)
    ok = True
    details = []
    for kind, v in value.items():
      sub_ok, sub_detail = _eval_single_check(kind, v, name, args)
      if collect:
        ctx["arg"][1] += 1
        if sub_ok:
          ctx["arg"][0] += 1
      ok = ok and sub_ok
      if sub_detail:
        details.append(sub_detail)
    return ok, "; ".join(details)
  return _run_single_check("eq", value, name, args, ctx, collect)


def _run_single_check(kind, value, name, args, ctx, collect) -> tuple:
  ok, detail = _eval_single_check(kind, value, name, args)
  if collect:
    ctx["arg"][1] += 1
    if ok:
      ctx["arg"][0] += 1
  return ok, detail


def _run_from_call(spec, name, args, ctx, collect) -> tuple:
  idx = spec["call"]
  pattern = spec["extract"]
  group = spec.get("group", 1)
  variants = spec.get("variants", ["{v}"])
  result_text = ctx["results"].get(idx)
  if result_text is None:
    return False, f"{name}: prior hop (expected call {idx + 1}) did not occur"
  m = re.search(pattern, result_text)
  if not m or m.lastindex < group:
    return False, f"{name}: no value matching /{pattern}/ in prior hop result"
  v = m.group(group)
  candidates = {v}
  if any("v12" in t for t in variants):
    candidates |= _time_variants(v)
  actual = str(args.get(name) or "").lower()
  ok = any(c.lower() in actual for c in candidates)
  if collect:
    ctx["flow"][1] += 1
    if ok:
      ctx["flow"][0] += 1
  if not ok:
    return False, f"{name}: expected value from prior hop ({v!r}) not in {actual[:80]!r}"
  return True, ""


def check_args(args_spec, args, ctx, collect=True) -> tuple:
  """Run all arg checks for one expected call. Returns (ok, [details]).

  A special top-level "either" key holds a list of sub-spec dicts (each
  {arg_name: spec}); it passes when any one sub-spec fully matches.
  """
  if not args_spec:
    return True, []
  if args is None:
    if collect:
      for _name in args_spec:
        ctx["arg"][1] += 1
    return False, ["tool arguments were not valid JSON"]
  ok = True
  details = []
  for name, spec in args_spec.items():
    if name == "either":
      continue
    if isinstance(spec, dict) and "from_call" in spec:
      sub_ok, sub_detail = _run_from_call(spec["from_call"], name, args, ctx, collect)
    else:
      sub_ok, sub_detail = _run_spec(spec, name, args, ctx, collect)
    ok = ok and sub_ok
    if sub_detail:
      details.append(sub_detail)
  if "either" in args_spec:
    alt_ok = False
    for sub in args_spec["either"]:
      sub_ok, _ = check_args(sub, args, ctx, collect=False)
      alt_ok = alt_ok or sub_ok
    if collect:
      ctx["arg"][1] += 1
      if alt_ok:
        ctx["arg"][0] += 1
    if not alt_ok:
      ok = False
      details.append(f"neither 'either' alternative matched: {args_spec['either']}")
  return ok, details


def _match_calls(expected, actual, ctx, ordered=True) -> tuple:
  """Match expected calls against actual calls.

  ordered=True: expected calls must appear as an ordered subsequence.
  ordered=False: independent hops may be done in any order (each expected
  call matches a distinct actual call of the same tool).
  For each expected call, the best-matching actual instance wins (handles
  retry-after-error). Returns (mapping, verdicts).

  Note on metrics: when an expected call is never made, no arg/dataflow
  metrics are collected for that hop, so arg_checks/dataflow_checks are
  computed only over hops that were actually made — a never-made hop does
  not count against the arg-accuracy metric (it is reported as a verdict
  failure instead). A from_call hop whose prior hop is missing IS counted
  as a failed dataflow check.
  """
  mapping = {}
  verdicts = []
  used = set()
  cursor = 0
  for i, exp in enumerate(expected):
    tools = [exp["tool"]] if exp.get("tool") else list(exp.get("tools") or [])
    if ordered:
      candidates = [j for j in range(cursor, len(actual)) if actual[j]["tool"] in tools]
    else:
      candidates = [j for j in range(len(actual)) if actual[j]["tool"] in tools and j not in used]
    if not candidates:
      verdicts.append(f"expected call {i + 1} ({' or '.join(tools)}) was never made")
      ctx["results"][i] = None
      continue
    chosen = None
    for j in candidates:
      sub_ok, _ = check_args(exp.get("args") or {}, actual[j].get("args"), ctx, collect=False)
      if sub_ok:
        chosen = j
        break
    if chosen is None:
      chosen = candidates[0]
      _, details = check_args(exp.get("args") or {}, actual[chosen].get("args"), ctx, collect=True)
      verdicts.extend(f"expected call {i + 1} ({' or '.join(tools)}): {d}" for d in details)
    else:
      check_args(exp.get("args") or {}, actual[chosen].get("args"), ctx, collect=True)
    mapping[i] = chosen
    used.add(chosen)
    ctx["results"][i] = actual[chosen].get("result")
    cursor = chosen + 1
  return mapping, verdicts


def _check_final(final_spec, final_text) -> tuple:
  text = final_text or ""
  # Normalize typographic apostrophes (U+2019) so '?-style regexes match.
  text = (text.replace("\u2018", "'").replace("\u2019", "'")
          .replace("\u201a", "'").replace("\u201b", "'"))
  if "or" in final_spec:
    for sub in final_spec["or"]:
      sub_ok, _ = _check_final(sub, text)
      if sub_ok:
        return True, ""
    return False, f"final answer matched no 'or' alternative, got: {text[:80]!r}"
  if final_spec.get("only_proposal_tag"):
    if PROPOSAL_TAG_RE.match(text):
      return True, ""
    return False, f"final answer must be exactly the [Proposal: <id>] tag, got: {text[:80]!r}"
  if "re" in final_spec:
    if re.search(final_spec["re"], text):
      return True, ""
    return False, f"final answer expected match /{final_spec['re']}/, got: {text[:80]!r}"
  if "contains" in final_spec:
    if str(final_spec["contains"]).lower() in text.lower():
      return True, ""
    return False, f"final answer expected to contain {final_spec['contains']!r}, got: {text[:80]!r}"
  return True, ""


def grade_expect(exp, trace) -> dict:
  """Grade one expect block against a trace."""
  verdicts = []
  ctx = {"results": {}, "arg": [0, 0], "flow": [0, 0]}
  actual = trace.get("calls") or []

  if exp.get("no_tool"):
    if actual:
      verdicts.append(f"expected no tool calls, model called: {[c['tool'] for c in actual]}")
  else:
    expected = exp.get("calls") or []
    if expected:
      _, call_verdicts = _match_calls(expected, actual, ctx, ordered=not exp.get("unordered"))
      verdicts.extend(call_verdicts)

  for tool in exp.get("forbid") or []:
    if any(c["tool"] == tool for c in actual):
      verdicts.append(f"forbidden tool called: {tool}")

  cap = _effective_cap(exp)
  if cap is not None and len(actual) > cap:
    verdicts.append(f"too many tool calls: {len(actual)} > {cap}")

  if "final" in exp:
    ok, detail = _check_final(exp["final"], trace.get("final_text"))
    if not ok:
      verdicts.append(detail)

  if trace.get("max_rounds_reached"):
    verdicts.append("max rounds reached — possible tool loop")
  for err in trace.get("errors") or []:
    verdicts.append(f"API error: {err}")

  first_call_ok = None
  expected = exp.get("calls") or []
  if expected and actual and not exp.get("no_tool"):
    tools = [expected[0]["tool"]] if expected[0].get("tool") else list(expected[0].get("tools") or [])
    first_call_ok = actual[0]["tool"] in tools

  return {
    "pass": not verdicts,
    "verdicts": verdicts,
    "first_call_ok": first_call_ok,
    "arg_checks": list(ctx["arg"]),
    "dataflow_checks": list(ctx["flow"]),
  }


def grade_case(case, trace) -> dict:
  """Grade a case (with optional variants) against a trace."""
  expect = case.get("expect") or {}
  expects = expect.get("variants") or [expect]
  best = None
  for exp in expects:
    res = grade_expect(exp, trace)
    if best is None:
      best = res
      continue
    better = (res["pass"] and not best["pass"]) or (res["pass"] == best["pass"] and
                                                    len(res["verdicts"]) < len(best["verdicts"]))
    if better:
      best = res
  return best
