"""
Offline gate replay over cached JSONL full analyses (ZERO API calls).

Recomputes final decisions under any gate parameters, reports metrics
(accuracy, balanced accuracy, precision, recall, F1, FPR, confusion matrix),
paired comparison vs standalone RoBERTa (exact McNemar p-value, paired
bootstrap 95% CI), and decision_path breakdown.
"""

import argparse
import json
import math
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agents.gate import evaluate_gate, load_gate_params  # noqa: E402


def load_cached_records(jsonl_path: str) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    with open(jsonl_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def compute_binary_metrics(y_true: np.ndarray, y_pred: np.ndarray) -> Dict[str, Any]:
    tp = int(np.sum((y_true == 1) & (y_pred == 1)))
    tn = int(np.sum((y_true == 0) & (y_pred == 0)))
    fp = int(np.sum((y_true == 0) & (y_pred == 1)))
    fn = int(np.sum((y_true == 1) & (y_pred == 0)))
    n = len(y_true)
    acc = (tp + tn) / n if n else 0.0
    tpr = tp / (tp + fn) if (tp + fn) else 0.0
    tnr = tn / (tn + fp) if (tn + fp) else 0.0
    fpr = fp / (fp + tn) if (fp + tn) else 0.0
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    f1 = (2 * prec * tpr) / (prec + tpr) if (prec + tpr) else 0.0
    bal_acc = 0.5 * (tpr + tnr)
    return {
        "n": n,
        "accuracy": round(acc, 6),
        "balanced_accuracy": round(bal_acc, 6),
        "precision": round(prec, 6),
        "recall": round(tpr, 6),
        "f1": round(f1, 6),
        "fpr": round(fpr, 6),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "confusion_matrix": [[tn, fp], [fn, tp]],
    }


def mcnemar_exact_p(y_true: np.ndarray, pred_a: np.ndarray, pred_b: np.ndarray) -> Dict[str, Any]:
    a_ok = pred_a == y_true
    b_ok = pred_b == y_true
    n01 = int(np.sum((~a_ok) & b_ok))  # B right, A wrong
    n10 = int(np.sum(a_ok & (~b_ok)))  # A right, B wrong
    n = n01 + n10
    if n == 0:
        return {"n01_b_better": n01, "n10_a_better": n10, "p_value": 1.0}
    k = min(n01, n10)
    # Two-sided exact binomial test with p=0.5
    tail = sum(math.comb(n, i) for i in range(k + 1)) / (2 ** n)
    p_val = min(1.0, 2.0 * tail)
    return {"n01_b_better": n01, "n10_a_better": n10, "p_value": round(p_val, 6)}


def paired_bootstrap_acc_diff(
    y_true: np.ndarray, pred_pipeline: np.ndarray, pred_roberta: np.ndarray, n_boot: int = 2000, seed: int = 42
) -> Dict[str, float]:
    rng = np.random.default_rng(seed)
    n = len(y_true)
    if n == 0:
        return {"mean_diff": 0.0, "ci95_low": 0.0, "ci95_high": 0.0}
    pipe_ok = (pred_pipeline == y_true).astype(float)
    rob_ok = (pred_roberta == y_true).astype(float)
    diff = pipe_ok - rob_ok
    idx = rng.integers(0, n, size=(n_boot, n))
    boot_means = diff[idx].mean(axis=1)
    return {
        "mean_diff": round(float(diff.mean()), 6),
        "ci95_low": round(float(np.percentile(boot_means, 2.5)), 6),
        "ci95_high": round(float(np.percentile(boot_means, 97.5)), 6),
    }


def replay_records(
    records: List[Dict[str, Any]], gate_params: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Replay `evaluate_gate` over cached records and compute full metrics."""
    y_true: List[int] = []
    y_pipe: List[int] = []
    y_rob: List[int] = []
    path_counts: Dict[str, int] = {}
    per_sample: List[Dict[str, Any]] = []

    for rec in records:
        analysis = rec["analysis"]
        gate_out = evaluate_gate(analysis, gate_params=gate_params)
        rob_pred = 1 if (analysis.get("roberta_output") or {}).get("is_manipulative") else 0
        pipe_pred = 1 if gate_out["final_decision"] == "manipulation" else 0
        yt = int(rec["true_label"])

        y_true.append(yt)
        y_pipe.append(pipe_pred)
        y_rob.append(rob_pred)
        dp = gate_out["decision_path"]
        path_counts[dp] = path_counts.get(dp, 0) + 1
        per_sample.append({
            "id": rec.get("id"),
            "true_label": yt,
            "roberta_pred": rob_pred,
            "pipeline_pred": pipe_pred,
            "decision_path": dp,
            "roberta_overridden": gate_out["roberta_overridden"],
        })

    yt_arr = np.asarray(y_true, dtype=int)
    yp_arr = np.asarray(y_pipe, dtype=int)
    yr_arr = np.asarray(y_rob, dtype=int)

    return {
        "n": len(records),
        "gate_params": gate_params or load_gate_params(),
        "pipeline_metrics": compute_binary_metrics(yt_arr, yp_arr),
        "roberta_metrics": compute_binary_metrics(yt_arr, yr_arr),
        "paired_vs_roberta": {
            "mcnemar": mcnemar_exact_p(yt_arr, yr_arr, yp_arr),
            "bootstrap_acc_diff": paired_bootstrap_acc_diff(yt_arr, yp_arr, yr_arr),
        },
        "decision_path_breakdown": path_counts,
        "per_sample": per_sample,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Offline replay of SignalGuard gate over cached JSONL.")
    ap.add_argument("--input-jsonl", required=True, help="Cached JSONL from run_pipeline_eval.py.")
    ap.add_argument("--gate-params", default=None, help="Path to gate_params.json (optional).")
    ap.add_argument("--output-json", default=None, help="Optional path to write replay summary JSON.")
    ap.add_argument("--label", default="", help="Optional label (e.g. 'retrospective, not an independent test').")
    args = ap.parse_args()

    records = load_cached_records(args.input_jsonl)
    params = load_gate_params(args.gate_params) if args.gate_params else load_gate_params()
    summary = replay_records(records, gate_params=params)
    if args.label:
        summary["evaluation_note"] = args.label

    printable = {k: v for k, v in summary.items() if k != "per_sample"}
    print(json.dumps(printable, indent=2))

    if args.output_json:
        os.makedirs(os.path.dirname(os.path.abspath(args.output_json)), exist_ok=True)
        with open(args.output_json, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
