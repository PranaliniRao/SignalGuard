"""
Grid-search gate parameters on cached VALIDATION analyses only and freeze the
selected parameters into config/gate_params.json.

Selection rule:
  Among settings with pipeline FPR <= RoBERTa FPR + 0.02 on validation,
  maximise balanced accuracy. Ties prefer the more conservative setting
  (narrower override band, higher n_rescue/g_rescue/m_veto).
  If no setting beats standalone RoBERTa on validation, freeze a no-override
  gate (allow_override=false) and report that plainly.
"""

import argparse
import datetime
import hashlib
import itertools
import json
import os
import sys
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from config import DEFAULT_GATE_PARAMS_PATH  # noqa: E402
from evaluation.replay_gate import load_cached_records, replay_records  # noqa: E402


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def calibrate_from_records(
    records: List[Dict[str, Any]],
    validation_sha256: Optional[str] = None,
    fpr_margin: float = 0.02,
) -> Dict[str, Any]:
    """Grid-search (lo, hi, n_rescue, g_rescue, m_veto) on cached validation records."""
    baseline = replay_records(records, gate_params={"allow_override": False, "calibrated": True})
    rob_m = baseline["roberta_metrics"]
    rob_bal_acc = rob_m["balanced_accuracy"]
    rob_fpr = rob_m["fpr"]

    lo_grid = [0.05, 0.10, 0.15, 0.20, 0.30]
    hi_grid = [0.70, 0.80, 0.85, 0.90, 0.95]
    n_rescue_grid = [3, 4, 5, 6]
    g_rescue_grid = [1, 2, 3]
    m_veto_grid = [3, 4, 5, 6]

    candidates: List[Dict[str, Any]] = []
    for lo, hi, n_r, g_r, m_v in itertools.product(
        lo_grid, hi_grid, n_rescue_grid, g_rescue_grid, m_veto_grid
    ):
        if lo >= hi:
            continue
        params = {
            "lo": lo,
            "hi": hi,
            "n_rescue": n_r,
            "g_rescue": g_r,
            "m_veto": m_v,
            "allow_override": True,
            "calibrated": True,
        }
        res = replay_records(records, gate_params=params)
        pm = res["pipeline_metrics"]
        if pm["fpr"] <= rob_fpr + fpr_margin and pm["balanced_accuracy"] > rob_bal_acc:
            # Conservative tie-breaker: narrower band (hi - lo smaller), higher thresholds
            conservativeness = (-(hi - lo), n_r, g_r, m_v)
            candidates.append({
                "params": params,
                "balanced_accuracy": pm["balanced_accuracy"],
                "fpr": pm["fpr"],
                "accuracy": pm["accuracy"],
                "conservativeness": conservativeness,
                "decision_path_breakdown": res["decision_path_breakdown"],
            })

    now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
    if not candidates:
        frozen = {
            "calibrated": True,
            "note": "No gate setting beat standalone RoBERTa on validation within FPR margin; froze no-override gate.",
            "lo": 0.50,
            "hi": 0.50,
            "n_rescue": 4,
            "g_rescue": 2,
            "m_veto": 4,
            "allow_override": False,
            "validation_sha256": validation_sha256,
            "calibrated_at": now_iso,
            "validation_roberta_metrics": rob_m,
            "selected_validation_metrics": rob_m,
        }
        return frozen

    best = max(candidates, key=lambda c: (c["balanced_accuracy"], c["conservativeness"]))
    p = best["params"]
    return {
        "calibrated": True,
        "note": "Calibrated on validation set; maximise balanced accuracy with FPR <= RoBERTa FPR + 0.02.",
        "lo": p["lo"],
        "hi": p["hi"],
        "n_rescue": p["n_rescue"],
        "g_rescue": p["g_rescue"],
        "m_veto": p["m_veto"],
        "allow_override": True,
        "validation_sha256": validation_sha256,
        "calibrated_at": now_iso,
        "validation_roberta_metrics": rob_m,
        "selected_validation_metrics": {
            "balanced_accuracy": best["balanced_accuracy"],
            "accuracy": best["accuracy"],
            "fpr": best["fpr"],
            "decision_path_breakdown": best["decision_path_breakdown"],
        },
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Calibrate and freeze gate_params.json from cached validation JSONL.")
    ap.add_argument("--validation-jsonl", required=True, help="Cached validation JSONL from run_pipeline_eval.py.")
    ap.add_argument("--validation-csv", required=True, help="Original validation CSV (for sha256 provenance).")
    ap.add_argument("--output-config", default=DEFAULT_GATE_PARAMS_PATH, help="Path to write frozen gate_params.json.")
    args = ap.parse_args()

    records = load_cached_records(args.validation_jsonl)
    val_sha = _sha256_file(args.validation_csv)
    frozen = calibrate_from_records(records, validation_sha256=val_sha)

    os.makedirs(os.path.dirname(os.path.abspath(args.output_config)), exist_ok=True)
    with open(args.output_config, "w", encoding="utf-8") as f:
        json.dump(frozen, f, indent=2)
    print(json.dumps(frozen, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
