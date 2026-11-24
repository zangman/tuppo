"""Aggregates eval results and writes result files + cross-model comparison."""

import csv
import glob
import json
import math
import os
import re
from datetime import datetime


def slugify_model(model: str) -> str:
  """Path-safe short name for a model id (basename, no .gguf)."""
  base = os.path.basename(str(model))
  base = re.sub(r"\.gguf$", "", base, flags=re.I)
  return re.sub(r"[^A-Za-z0-9._-]", "-", base) or "model"


def compute_metrics(case_results) -> dict:
  total = len(case_results)
  passed = sum(1 for c in case_results if c["pass"])
  passed_all = sum(1 for c in case_results if c.get("pass_all"))
  by_category = {}
  for c in case_results:
    p, t = by_category.get(c["category"], (0, 0))
    by_category[c["category"]] = [p + (1 if c["pass"] else 0), t + 1]

  arg_p = arg_t = flow_p = flow_t = fc_p = fc_t = 0
  latencies, call_counts = [], []
  api_errors = bad_json = rbac = maxed = 0
  for c in case_results:
    for r in c["repeats"]:
      arg_p += r["arg_checks"][0]
      arg_t += r["arg_checks"][1]
      flow_p += r["dataflow_checks"][0]
      flow_t += r["dataflow_checks"][1]
      if r["first_call_ok"] is not None:
        fc_t += 1
        fc_p += 1 if r["first_call_ok"] else 0
      latencies.append(r["latency_s"])
      call_counts.append(len(r["calls"]))
      api_errors += len(r["errors"])
      if r["max_rounds_reached"]:
        maxed += 1
      for call in r["calls"]:
        if not call.get("args_ok", True):
          bad_json += 1
        if call.get("rbac_blocked"):
          rbac += 1

  def _pct(p, t):
    return round(p / t, 4) if t else None

  def _p95(xs):
    if not xs:
      return None
    return round(xs[max(0, math.ceil(0.95 * len(xs)) - 1)], 2)

  return {
    "cases": total,
    "passed": passed,
    "passed_all_repeats": passed_all,
    "pass_rate": _pct(passed, total),
    "pass_rate_by_category": {
      k: {
        "passed": v[0],
        "total": v[1],
        "rate": _pct(v[0], v[1])
      } for k, v in sorted(by_category.items())
    },
    "first_call_accuracy": _pct(fc_p, fc_t),
    "arg_accuracy": _pct(arg_p, arg_t),
    "dataflow_accuracy": _pct(flow_p, flow_t),
    "avg_tool_calls": round(sum(call_counts) / len(call_counts), 2) if call_counts else None,
    "avg_latency_s": round(sum(latencies) / len(latencies), 2) if latencies else None,
    "p95_latency_s": _p95(sorted(latencies)),
    "api_errors": api_errors,
    "bad_json_args": bad_json,
    "rbac_hits": rbac,
    "max_rounds_cases": maxed,
  }


def save_result(out_dir: str, model: str, endpoint: str, case_results, args) -> str:
  """Write a timestamped per-model result file. Returns its path."""
  os.makedirs(out_dir, exist_ok=True)
  now = datetime.now()
  fname = f"{slugify_model(model)}_{now:%Y%m%d-%H%M%S}.json"
  payload = {
    "model": model,
    "model_slug": slugify_model(model),
    "endpoint": endpoint,
    "ran_at": now.isoformat(timespec="seconds"),
    "repeat": args.repeat,
    "live_web": args.live_web,
    "date_context": not args.no_date_context,
    "metrics": compute_metrics(case_results),
    "cases": case_results,
  }
  path = os.path.join(out_dir, fname)
  with open(path, "w") as f:
    json.dump(payload, f, indent=2)
  return path


def load_runs(out_dir: str):
  """All result files in out_dir as (filename, data), newest-first per model."""
  runs = []
  for path in glob.glob(os.path.join(out_dir, "*.json")):
    try:
      with open(path) as f:
        data = json.load(f)
    except (json.JSONDecodeError, OSError):
      continue
    if "model" not in data or "cases" not in data:
      continue
    runs.append((os.path.basename(path), data))
  latest = {}
  for fname, data in runs:
    slug = data.get("model_slug") or slugify_model(data.get("model", ""))
    if slug not in latest or data.get("ran_at", "") > latest[slug][1].get("ran_at", ""):
      latest[slug] = (fname, data)
  return sorted(latest.values(), key=lambda x: (x[1]["metrics"].get("pass_rate") or 0.0), reverse=True)


CAT_COLUMNS = ["whatsapp", "scheduling", "calendar", "email", "drive", "multihop"]


def _cat_cell(metrics, cat):
  entry = metrics.get("pass_rate_by_category", {}).get(cat)
  if not entry:
    return "—"
  return f"{int(round(100 * entry['rate']))}% ({entry['passed']}/{entry['total']})"


def _other(metrics) -> str:
  known = set(CAT_COLUMNS)
  p = t = 0
  for cat, entry in metrics.get("pass_rate_by_category", {}).items():
    if cat in known:
      continue
    p += entry["passed"]
    t += entry["total"]
  if not t:
    return "—"
  return f"{int(round(100 * p / t))}% ({p}/{t})"


def _fmt_rate(v):
  return "—" if v is None else f"{int(round(100 * v))}%"


def run_comparison(out_dir: str):
  """Rebuild comparison.md + comparison.csv from the latest run per model."""
  rows = load_runs(out_dir)
  if not rows:
    print(f"No result files found in {out_dir}")
    return None

  lines = ["# Tool-calling eval comparison", ""]
  lines.append(f"Generated {datetime.now():%Y-%m-%d %H:%M} — latest run per model, from `{out_dir}`.")
  lines.append("")
  header = ("| Model | Run | Pass | WhatsApp | Scheduling | Calendar | Email | Drive | Multi-hop | Other | "
            "First call | Args | Dataflow | Avg calls | Avg lat (s) | p95 (s) | Errors |")
  lines.append(header)
  lines.append("|" + "---|" * (len(header.split("|")) - 2))
  for _fname, data in rows:
    m = data["metrics"]
    model = data["model_slug"]
    run_at = (data.get("ran_at") or "")[:16]
    lines.append(f"| {model} | {run_at} | {_fmt_rate(m['pass_rate'])} ({m['passed']}/{m['cases']}) | " +
                 " | ".join([_cat_cell(m, c) for c in CAT_COLUMNS] + [
                   _other(m),
                   _fmt_rate(m.get("first_call_accuracy")),
                   _fmt_rate(m.get("arg_accuracy")),
                   _fmt_rate(m.get("dataflow_accuracy")),
                   str(m.get("avg_tool_calls") if m.get("avg_tool_calls") is not None else "—"),
                   str(m.get("avg_latency_s") if m.get("avg_latency_s") is not None else "—"),
                   str(m.get("p95_latency_s") if m.get("p95_latency_s") is not None else "—"),
                   str(m.get("api_errors", 0)),
                 ]) + " |")
  lines.append("")

  # Failure detail
  has_failures = False
  for _fname, data in rows:
    failed = [c for c in data["cases"] if not c["pass"]]
    if not failed:
      continue
    has_failures = True
    lines.append(f"## Failures — {data['model_slug']}")
    lines.append("")
    for c in failed:
      verdicts = "; ".join(c["best"]["verdicts"]) or "n/a"
      lines.append(f"- `{c['id']}` ({c['category']}): {verdicts[:300]}")
    lines.append("")
  if not has_failures:
    lines.append("All cases passed in every latest run.")
    lines.append("")

  md_path = os.path.join(out_dir, "comparison.md")
  with open(md_path, "w") as f:
    f.write("\n".join(lines))

  csv_path = os.path.join(out_dir, "comparison.csv")
  with open(csv_path, "w", newline="") as f:
    writer = csv.writer(f)
    writer.writerow(["model", "run_at", "case_id", "category", "pass", "rounds", "n_calls", "latency_s", "verdicts"])
    for _fname, data in rows:
      for c in data["cases"]:
        best = c["best"]
        writer.writerow([
          data["model_slug"],
          (data.get("ran_at") or "")[:16],
          c["id"],
          c["category"],
          int(c["pass"]),
          best["rounds"],
          len(best["calls"]),
          best["latency_s"],
          "; ".join(best["verdicts"])[:500],
        ])

  print(f"Comparison written to:\n  {md_path}\n  {csv_path}")
  print()
  table_start = next(i for i, line in enumerate(lines) if line.startswith("| Model"))
  table = [line for line in lines[table_start:] if line.startswith("|")]
  print("\n".join(table))
  return md_path
