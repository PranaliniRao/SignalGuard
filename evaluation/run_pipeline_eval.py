"""
Run orchestrator.analyze() on a samples CSV and save FULL per-sample shared
analyses to JSONL (with per-sample checkpointing, resume, quota-error circuit
breaker, and pipeline_version / prompt_hash consistency enforcement).

Do NOT run against live Groq without explicit approval.
"""

import argparse
import csv
import hashlib
import json
import os
import random
import sys
import time
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from agents.prompts_v2 import compute_prompt_hash  # noqa: E402
from config import get_llm_temperature, get_pipeline_version  # noqa: E402

DEFAULT_BAND_PROB_CSV = os.path.join(
    ROOT, "evaluation_results", "final_statistical_analysis", "validation_probabilities.csv"
)
DEFAULT_BAND_OUT_JSONL = os.path.join(
    ROOT, "evaluation", "results", "v2_validation_band20.jsonl"
)


def _row_id(row: Dict[str, str], idx: int) -> str:
    if row.get("source_row"):
        return str(row["source_row"])
    text = row.get("text", "")
    return f"row_{idx}_{hashlib.sha1(text.encode('utf-8')).hexdigest()[:10]}"


def _load_balanced_subset(
    csv_path: str, limit: Optional[int], seed: int
) -> List[Dict[str, Any]]:
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    if limit is None or limit >= len(rows):
        return [
            {"id": _row_id(r, i), "text": r["text"], "true_label": int(r.get("true_label", r.get("label")))}
            for i, r in enumerate(rows)
        ]

    pos = [
        {"id": _row_id(r, i), "text": r["text"], "true_label": int(r.get("true_label", r.get("label")))}
        for i, r in enumerate(rows)
        if int(r.get("true_label", r.get("label"))) == 1
    ]
    neg = [
        {"id": _row_id(r, i), "text": r["text"], "true_label": int(r.get("true_label", r.get("label")))}
        for i, r in enumerate(rows)
        if int(r.get("true_label", r.get("label"))) == 0
    ]
    rng = random.Random(seed)
    rng.shuffle(pos)
    rng.shuffle(neg)
    half = limit // 2
    selected = pos[:half] + neg[: limit - half]
    rng.shuffle(selected)
    return selected


def _load_band_subset(
    csv_path: str, limit: int, seed: int, lo: float = 0.20, hi: float = 0.80
) -> List[Dict[str, Any]]:
    """Select rows strictly by lo < p_manipulative < hi (never by label)."""
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    in_band = [
        {
            "id": _row_id(r, i),
            "text": r["text"],
            "true_label": int(r.get("true_label", r.get("label"))),
            "p_manipulative_precomputed": float(r["p_manipulative"]),
        }
        for i, r in enumerate(rows)
        if lo < float(r["p_manipulative"]) < hi
    ]
    rng = random.Random(seed)
    rng.shuffle(in_band)
    return in_band[:limit]


def _load_existing_jsonl(out_path: str, expected_pv: str, expected_hash: str) -> Dict[str, Dict[str, Any]]:
    done: Dict[str, Dict[str, Any]] = {}
    if not os.path.exists(out_path):
        return done
    with open(out_path, "r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            pv = rec.get("pipeline_version")
            ph = rec.get("prompt_hash")
            if pv != expected_pv or ph != expected_hash:
                raise RuntimeError(
                    f"Refusing to mix results in {out_path} (line {line_no}): "
                    f"existing ({pv}, {ph}) != current ({expected_pv}, {expected_hash})."
                )
            done[str(rec["id"])] = rec
    return done


def main() -> int:
    ap = argparse.ArgumentParser(description="Run SignalGuard pipeline evaluation with JSONL checkpointing.")
    ap.add_argument("--input-csv", default=None, help="CSV with text and label/true_label columns.")
    ap.add_argument("--output-jsonl", default=None, help="JSONL file to write/resume full analyses.")
    ap.add_argument("--limit", type=int, default=None, help="Subset size (optional; defaults to 20 in --band-only).")
    ap.add_argument("--seed", type=int, default=42, help="Deterministic subset seed.")
    ap.add_argument("--band-only", action="store_true", help="Select rows strictly by 0.20 < p_manipulative < 0.80 from validation_probabilities.csv and set LLM_TEMPERATURE=0.")
    ap.add_argument("--max-consecutive-429", type=int, default=3, help="Stop safely after N consecutive 429 failures.")
    ap.add_argument("--sleep-seconds", type=float, default=0.0, help="Optional delay between samples.")
    ap.add_argument("--dry-run-estimate", action="store_true", help="Print sample count and cost estimate without calling orchestrator.")
    args = ap.parse_args()

    if args.band_only:
        os.environ["LLM_TEMPERATURE"] = "0"
        input_csv = args.input_csv or DEFAULT_BAND_PROB_CSV
        output_jsonl = args.output_jsonl or DEFAULT_BAND_OUT_JSONL
        limit = args.limit if args.limit is not None else 20
        items = _load_band_subset(input_csv, limit, args.seed, lo=0.20, hi=0.80)
        selection_mode = "band_only"
    else:
        if not args.input_csv or not args.output_jsonl:
            ap.error("--input-csv and --output-jsonl are required unless --band-only is set.")
        input_csv = args.input_csv
        output_jsonl = args.output_jsonl
        items = _load_balanced_subset(input_csv, args.limit, args.seed)
        selection_mode = "balanced"

    pv = get_pipeline_version()
    ph = compute_prompt_hash(pv)
    llm_temp = get_llm_temperature()
    done = _load_existing_jsonl(output_jsonl, pv, ph)
    todo = [it for it in items if it["id"] not in done]

    print(f"Pipeline version : {pv}")
    print(f"Prompt hash      : {ph}")
    print(f"Selection mode   : {selection_mode}")
    print(f"LLM temperature  : {llm_temp}")
    print(f"Total selected   : {len(items)} (already cached: {len(done)}, remaining: {len(todo)})")

    if args.dry_run_estimate:
        min_req = len(todo) * 10
        print(f"Estimated minimum requests (10/sample): {min_req}")
        return 0

    import orchestrator  # noqa: E402

    os.makedirs(os.path.dirname(os.path.abspath(output_jsonl)), exist_ok=True)
    consecutive_429 = 0
    failures = 0

    with open(output_jsonl, "a", encoding="utf-8") as out_f:
        for idx, item in enumerate(todo, 1):
            try:
                analysis = orchestrator.analyze(item["text"])
                usage = analysis.get("usage") or {}
                retry_429 = (usage.get("retry_causes") or {}).get("http_429", 0)
                if analysis.get("integrity", {}).get("status") == "inconclusive" and retry_429 > 0:
                    consecutive_429 += 1
                else:
                    consecutive_429 = 0

                record = {
                    "id": item["id"],
                    "true_label": item["true_label"],
                    "pipeline_version": analysis.get("pipeline_version", pv),
                    "prompt_hash": analysis.get("prompt_hash", ph),
                    "llm_temperature": llm_temp,
                    "selection_mode": selection_mode,
                    "seed": args.seed,
                    "analysis": analysis,
                }
                if "p_manipulative_precomputed" in item:
                    record["p_manipulative_precomputed"] = item["p_manipulative_precomputed"]
                out_f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
                out_f.flush()
                print(f"[{idx}/{len(todo)}] id={item['id']} saved.", flush=True)
            except Exception as exc:
                failures += 1
                msg = str(exc)
                if "429" in msg or "busy" in msg.lower():
                    consecutive_429 += 1
                print(f"[{idx}/{len(todo)}] id={item['id']} ERROR: {msg}", flush=True)

            if consecutive_429 >= args.max_consecutive_429:
                print(f"Stopping safely after {consecutive_429} consecutive rate-limit (429) errors.")
                break
            if args.sleep_seconds > 0 and idx < len(todo):
                time.sleep(args.sleep_seconds)

    total_cached = len(done) + (len(todo) - failures)
    print(f"Run summary: selected={len(items)}, cached_total={total_cached}, failures={failures}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
