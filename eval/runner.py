"""CLI runner: executes eval cases against an OpenAI-compatible LLM endpoint.

The model is autodetected from GET /v1/models (single served model); use
--model to override (e.g. vLLM aliases). Every run saves
<out>/<model_slug>_<YYYYmmdd-HHMMSS>.json.
"""

import argparse
import asyncio
import copy
import json
import os
import time
import uuid
from datetime import datetime, timezone

import requests

import core_brain
from eval.cases import ALL_TAGS, get_cases
from eval.report import run_comparison, save_result, slugify_model
from eval.sandbox import SGT, Sandbox
from eval.scoring import grade_case
from tools.tool_definitions import ADMIN_TOOLS, PUBLIC_TOOLS, WHATSAPP_TOOLS

TIER_TOOLS = {"tg": ADMIN_TOOLS, "wa": WHATSAPP_TOOLS, "pub": PUBLIC_TOOLS}
TIER_SESSION_PREFIX = {"tg": "tg_eval", "wa": "wa_eval", "pub": "pub_eval"}
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def date_context() -> str:
  now = datetime.now(timezone.utc).astimezone(SGT)
  return f"[Current time: {now:%Y-%m-%d %H:%M} {now:%A} (SGT, UTC+8)] "


def _extract_model_ids(payload) -> list:
  """Model ids from /v1/models; tolerates OpenAI 'data' and 'models' variants."""
  items = payload.get("data") or payload.get("models") or []
  if isinstance(items, dict):
    items = [items]
  ids = []
  for m in items:
    if not isinstance(m, dict):
      continue
    mid = m.get("id") or m.get("name") or m.get("model")
    if mid:
      ids.append(mid)
  return ids


def detect_model(endpoint: str, override: str = None, timeout: float = 10.0) -> str:
  try:
    resp = requests.get(f"{endpoint}/v1/models", timeout=timeout)
    resp.raise_for_status()
    ids = _extract_model_ids(resp.json())
  except Exception as e:
    if override:
      print(f"WARNING: could not reach {endpoint}/v1/models ({e}); using --model {override!r}")
      return override
    raise SystemExit(f"ERROR: cannot reach {endpoint}/v1/models: {e}\nStart your model server first.") from None
  if override:
    if override not in ids:
      print(f"WARNING: --model {override!r} not among served models {ids}; using it as-is")
    return override
  if len(ids) == 1:
    return ids[0]
  raise SystemExit(f"ERROR: endpoint serves {len(ids)} models; pass --model to pick one:\n  " + "\n  ".join(ids))


async def run_case(case, endpoint, model, timeout, max_rounds, date_ctx, live_web):
  """Run one case in a fresh sandbox. Returns the trace dict."""
  sandbox = Sandbox(case.get("setup"), live_web=live_web)
  sandbox.start()
  trace = {
    "calls": [],
    "final_text": None,
    "rounds": 0,
    "errors": [],
    "max_rounds_reached": False,
    "latency_s": 0.0,
    "usage": {},
    "side_effects": {
      "telegram_sends": 0,
      "config_saves": 0
    },
  }
  try:
    session_id = f"{TIER_SESSION_PREFIX[case['tier']]}_{case['id']}_{uuid.uuid4().hex[:8]}"
    tools = TIER_TOOLS[case["tier"]]
    user_msg = (date_ctx if date_ctx else "") + case["input"]
    messages = [copy.deepcopy(core_brain._STARTER_MESSAGES[0]), {"role": "user", "content": user_msg}]
    for round_no in range(1, max_rounds + 1):
      trace["rounds"] = round_no
      payload = {
        "messages": messages,
        "stream": False,
        "tools": tools,
        "tool_choice": "auto",
      }
      if model:
        payload["model"] = model
      t0 = time.monotonic()
      try:
        resp = requests.post(f"{endpoint}/v1/chat/completions", json=payload, timeout=timeout)
        resp.raise_for_status()
        data = resp.json()
      except Exception as e:
        trace["errors"].append(f"round {round_no}: {type(e).__name__}: {e}")
        break
      trace["latency_s"] = round(trace["latency_s"] + (time.monotonic() - t0), 2)
      if data.get("usage"):
        trace["usage"] = data["usage"]
      msg = data["choices"][0]["message"]
      tool_calls = msg.get("tool_calls")
      if not tool_calls:
        trace["final_text"] = msg.get("content") or ""
        break
      messages.append(msg)
      for tc in tool_calls:
        name = tc.get("function", {}).get("name", "?")
        raw = tc.get("function", {}).get("arguments") or "{}"
        try:
          args = json.loads(raw)
          args_ok = True
        except json.JSONDecodeError:
          args, args_ok = None, False
        if args_ok:
          try:
            res_msg = await core_brain.execute_tool(tc, session_id)
            result = str(res_msg.get("content", ""))
          except Exception as e:
            result = f"Tool execution error: {e}"
        else:
          result = "Error: tool arguments were not valid JSON."
        messages.append({"role": "tool", "tool_call_id": tc.get("id", ""), "content": result})
        trace["calls"].append({
          "round": round_no,
          "tool": name,
          "args": args,
          "args_ok": args_ok,
          "result": result,
          "rbac_blocked": "SECURITY ALERT" in result,
        })
    else:
      trace["max_rounds_reached"] = True
  finally:
    trace["side_effects"] = {
      "telegram_sends": len(sandbox.state["telegram_sends"]),
      "config_saves": len(sandbox.state["config_saves"]),
    }
    sandbox.stop()
  return trace


async def run_all(cases, endpoint, model, args):
  results = []
  total = len(cases)
  for i, case in enumerate(cases, 1):
    repeats = []
    for _r in range(args.repeat):
      trace = await run_case(case, endpoint, model, args.timeout, args.max_rounds, args.date_context, args.live_web)
      grade = grade_case(case, trace)
      repeats.append({
        "pass": grade["pass"],
        "verdicts": grade["verdicts"],
        "first_call_ok": grade["first_call_ok"],
        "arg_checks": grade["arg_checks"],
        "dataflow_checks": grade["dataflow_checks"],
        "rounds": trace["rounds"],
        "latency_s": trace["latency_s"],
        "usage": trace["usage"],
        "calls": [{
          "round": c["round"],
          "tool": c["tool"],
          "args": c["args"],
          "args_ok": c["args_ok"],
          "rbac_blocked": c["rbac_blocked"],
          "result_preview": (c["result"] or "")[:300],
        } for c in trace["calls"]],
        "final_text_preview": (trace["final_text"] or "")[:500],
        "errors": trace["errors"],
        "max_rounds_reached": trace["max_rounds_reached"],
        "side_effects": trace["side_effects"],
      })
      status = "PASS" if grade["pass"] else "FAIL"
      print(f"[{i}/{total}] {case['id']}: {status}" +
            (f"  ({grade['verdicts'][0][:120]})" if grade["verdicts"] else ""))
    passed = any(r["pass"] for r in repeats)
    passed_all = all(r["pass"] for r in repeats)
    best = min(repeats, key=lambda r: (not r["pass"], len(r["verdicts"])))
    results.append({
      "id": case["id"],
      "category": case["category"],
      "tier": case["tier"],
      "pass": passed,
      "pass_all": passed_all,
      "repeat": args.repeat,
      "repeats": repeats,
      "best": best,
    })
  return results


def print_summary(results, model, endpoint, path):
  passed = sum(1 for c in results if c["pass"])
  passed_all = sum(1 for c in results if c.get("pass_all"))
  repeats = max((c.get("repeat") or 1 for c in results), default=1)
  print()
  print("=" * 72)
  print(f"Model:    {model}")
  print(f"Endpoint: {endpoint}")
  print(f"Pass (any repeat):  {passed}/{len(results)}")
  if repeats > 1:
    print(f"Pass (all repeats): {passed_all}/{len(results)}")
  print(f"Repeat: {repeats}")
  by_cat = {}
  for c in results:
    p, t = by_cat.get(c["category"], (0, 0))
    by_cat[c["category"]] = [p + (1 if c["pass"] else 0), t + 1]
  for cat in sorted(by_cat):
    p, t = by_cat[cat]
    print(f"  {cat:<12} {p}/{t}")
  failed = [c for c in results if not c["pass"]]
  if failed:
    print()
    print("Failures:")
    for c in failed:
      print(f"  - {c['id']}: {'; '.join(c['best']['verdicts'])[:200]}")
  print()
  print(f"Result saved: {path}")


def main(argv=None) -> int:
  parser = argparse.ArgumentParser(description="tuppo tool-calling eval suite")
  parser.add_argument(
    "--endpoint", default="http://localhost:8080", help="OpenAI-compatible base URL (default: %(default)s)")
  parser.add_argument("--model", default=None, help="model id override (autodetected by default)")
  parser.add_argument("--case", action="append", default=[], help="run only this case id (repeatable)")
  parser.add_argument("--case-tag", default=None, help=f"comma-separated categories: {','.join(ALL_TAGS)}")
  parser.add_argument("--repeat", type=int, default=1, help="repeats per case (default: %(default)s)")
  parser.add_argument("--timeout", type=float, default=300.0, help="per-request timeout in s")
  parser.add_argument("--max-rounds", type=int, default=8, help="max tool rounds per case")
  parser.add_argument(
    "--out", default=os.path.join(ROOT_DIR, "eval", "results"), help="results directory (default: %(default)s)")
  parser.add_argument("--live-web", action="store_true", help="use real SearXNG/web instead of stubs")
  parser.add_argument("--no-date-context", action="store_true", help="do not prepend the [Current time: ...] context")
  parser.add_argument("--compare", action="store_true", help="rebuild comparison from results/ and exit")
  args = parser.parse_args(argv)

  if args.compare:
    run_comparison(args.out)
    return 0

  case_tags = [t.strip() for t in args.case_tag.split(",")] if args.case_tag else None
  if case_tags:
    unknown = set(case_tags) - set(ALL_TAGS)
    if unknown:
      parser.error(f"unknown case tag(s) {sorted(unknown)}; available: {ALL_TAGS}")
  cases = get_cases(args.case or None, case_tags)
  if not cases:
    parser.error("no cases matched the given filters")

  model = detect_model(args.endpoint, args.model)
  print(f"Evaluating {len(cases)} case(s) | model: {slugify_model(model)} | {args.endpoint}")
  print(f"date context: {'on' if not args.no_date_context else 'off'} | live web: {args.live_web}"
        f" | repeat: {args.repeat}")
  print("-" * 72)

  args.date_context = None if args.no_date_context else date_context()
  results = asyncio.run(run_all(cases, args.endpoint, model, args))
  path = save_result(args.out, model, args.endpoint, results, args)
  print_summary(results, model, args.endpoint, path)
  return 0


if __name__ == "__main__":
  raise SystemExit(main())
