"""Unit tests for result storage and comparison."""

import json
import os

from eval.report import compute_metrics, load_runs, run_comparison, save_result, slugify_model


class _Args:
  repeat = 1
  live_web = False
  no_date_context = False


def test_slugify_model():
  assert slugify_model("/home/x/models/Qwen3.8-27B-UD-Q6_K_L.gguf") == "Qwen3.8-27B-UD-Q6_K_L"
  assert slugify_model("gpt-oss-20b") == "gpt-oss-20b"


def _case_result(case_id, category, passed, verdicts=None):
  repeat = {
    "pass": passed,
    "verdicts": verdicts or [],
    "first_call_ok": bool(passed),
    "arg_checks": [1, 1] if passed else [0, 1],
    "dataflow_checks": [0, 0],
    "rounds": 2,
    "latency_s": 1.5,
    "usage": {},
    "calls": [{
      "round": 1,
      "tool": "calc",
      "args": {},
      "args_ok": True,
      "rbac_blocked": False,
      "result_preview": "72"
    }],
    "final_text_preview": "72",
    "errors": [],
    "max_rounds_reached": False,
    "side_effects": {
      "telegram_sends": 0,
      "config_saves": 0
    },
  }
  return {
    "id": case_id,
    "category": category,
    "tier": "tg",
    "pass": passed,
    "repeat": 1,
    "repeats": [repeat],
    "best": repeat,
  }


def test_compute_metrics(tmp_path):
  results = [
    _case_result("a", "calc", True),
    _case_result("b", "calc", False, ["boom"]),
    _case_result("c", "whatsapp", True),
  ]
  m = compute_metrics(results)
  assert m["cases"] == 3
  assert m["passed"] == 2
  assert m["pass_rate"] == round(2 / 3, 4)
  assert m["pass_rate_by_category"]["calc"] == {"passed": 1, "total": 2, "rate": 0.5}
  assert m["arg_accuracy"] == round(2 / 3, 4)
  assert m["first_call_accuracy"] == round(2 / 3, 4)
  assert m["avg_tool_calls"] == 1.0


def test_save_and_load_roundtrip(tmp_path):
  results = [_case_result("a", "calc", True)]
  path = save_result(str(tmp_path), "/models/Qwen-Test.gguf", "http://localhost:8080", results, _Args())
  assert os.path.exists(path)
  assert os.path.basename(path).startswith("Qwen-Test_")
  assert os.path.basename(path).endswith(".json")
  with open(path) as f:
    data = json.load(f)
  assert data["model"] == "/models/Qwen-Test.gguf"
  assert data["model_slug"] == "Qwen-Test"

  runs = load_runs(str(tmp_path))
  assert len(runs) == 1
  assert runs[0][1]["model_slug"] == "Qwen-Test"


def test_latest_run_wins(tmp_path):
  results = [_case_result("a", "calc", True)]
  p1 = save_result(str(tmp_path), "ModelA", "e", results, _Args())
  # second run of same model, newer ran_at
  import time
  time.sleep(1.1)
  p2 = save_result(str(tmp_path), "ModelA", "e", results, _Args())
  assert p1 != p2
  runs = load_runs(str(tmp_path))
  assert len(runs) == 1
  assert runs[0][0] == os.path.basename(p2)


def test_run_comparison(tmp_path):
  results = [
    _case_result("a", "calc", True),
    _case_result("b", "whatsapp", False, ["expected call 1 (get_pending_messages) was never made"]),
  ]
  save_result(str(tmp_path), "ModelA", "e", results, _Args())
  import time
  time.sleep(1.1)
  save_result(str(tmp_path), "ModelB", "e", [_case_result("a", "calc", True)], _Args())
  md = run_comparison(str(tmp_path))
  assert os.path.exists(md)
  assert os.path.exists(os.path.join(str(tmp_path), "comparison.csv"))
  with open(md) as f:
    text = f.read()
  assert "ModelA" in text
  assert "ModelB" in text
  assert "get_pending_messages" in text
