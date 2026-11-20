"""
Time-boxed completion of Phase 2 (reuses evaluate_roberta.py for split building and metrics).
Priority order; an evaluation that cannot finish before the deadline is reported NOT RUN (no partial metrics).
Predictions are cached per (max_length, exact text), and earlier 256-token predictions from
predictions_prelim.csv are reused (same model, same text, same max_length).

  python evaluation/evaluate_phase2_fast.py --budget 140
  python evaluation/evaluate_roberta.py --from-predictions --tag phase2     # verify metrics from CSV only
"""
import argparse
import csv
import hashlib
import json
import os
import re
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import evaluate_roberta as E  # noqa: E402

B = 200


class OutOfTime(Exception):
    pass


def sha12(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--budget", type=float, default=140.0)
    ap.add_argument("--dataset", default=r"C:\Users\l\OneDrive\Documents\emotion model\THE_DATASET.csv")
    ap.add_argument("--goat", default=r"C:\Users\l\OneDrive\Documents\emotion model\THE_GOAT101.csv")
    args = ap.parse_args()
    t0 = time.time()
    deadline = t0 + args.budget

    import torch, transformers, sklearn
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    sets, info = E.build_sets(args.dataset, args.goat)
    tok = AutoTokenizer.from_pretrained(E.MODEL_DIR)
    model = AutoModelForSequenceClassification.from_pretrained(E.MODEL_DIR).eval()
    print(f"setup done in {time.time() - t0:.1f}s", flush=True)

    # cache: (max_len, text) -> p_manipulative ; preload earlier 256-token predictions (matched by text hash)
    cache = {}
    prelim = os.path.join(E.OUT_DIR, "predictions_prelim.csv")
    prelim_by_hash = {}
    if os.path.exists(prelim):
        for r in csv.DictReader(open(prelim, newline="", encoding="utf-8")):
            if r["eval"] == "B2_leakfree_256":
                prelim_by_hash[r["text_sha1"]] = float(r["p_manipulative"])

    def probs_for(items, max_len):
        """p(manipulative) for each item; computes only texts missing from the cache; raises OutOfTime."""
        texts = [it[2] for it in items]
        todo = []
        for t in dict.fromkeys(texts):
            if (max_len, t) in cache:
                continue
            if max_len == 256 and sha12(t) in prelim_by_hash:
                cache[(max_len, t)] = prelim_by_hash[sha12(t)]
                continue
            todo.append(t)
        todo.sort(key=len)
        with torch.inference_mode():
            for s in range(0, len(todo), 32):
                if time.time() > deadline:
                    raise OutOfTime()
                batch = todo[s:s + 32]
                enc = tok(batch, return_tensors="pt", truncation=True, padding=True, max_length=max_len)
                p = torch.softmax(model(**enc).logits, dim=-1)[:, 1].double().numpy()
                for t, v in zip(batch, p):
                    cache[(max_len, t)] = float(v)
        return np.array([cache[(max_len, t)] for t in texts]), len(todo)

    # multiplicities of the 5,341 additional neutral rows
    goat_rows = E.read_rows(args.goat)
    base_norm = {E.norm(t) for t, _ in E.read_rows(args.dataset)}
    goat_all = [(k, t, y) for k, (t, y) in enumerate(goat_rows) if E.norm(t) not in base_norm]
    distinct_goat = sets["goat101_unseen_neutral_distinct"]
    distinct_by_norm = {E.norm(it[2]): it for it in distinct_goat}

    results, pred_rows, order = {}, [], []

    def finish(key, role, max_len, items, p1, secs, new_texts, note=""):
        y = np.array([it[3] for it in items]); pred = (p1 >= 0.5).astype(int)
        m = E.compute_metrics(y, pred)
        results[key] = {"status": "PASS", "role": role, "max_length": max_len, "n": len(items), "seconds": round(secs, 1),
                        "texts_newly_computed": new_texts, "note": note, "metrics": m, "ci95_bootstrap": E.bootstrap_ci(y, pred, b=B)}
        for it, pr, pp in zip(items, pred, p1):
            pred_rows.append([key, it[0], it[1], sha12(it[2]), it[3], int(pr), f"{pp:.6f}"])
        print(f"[{key}] PASS n={len(items)} acc={m['accuracy']:.4f} ({secs:.1f}s, {new_texts} texts computed)", flush=True)

    def not_run(key, role, max_len, reason):
        results[key] = {"status": "NOT RUN", "role": role, "max_length": max_len, "reason": reason}
        print(f"[{key}] NOT RUN - {reason}", flush=True)

    leak = sets["leak_free_unique"]; recon = sets["reconstruction_split_3590"]
    # ---- 1. leak-free @512 (priority)
    key, role = "1_leakfree_512", "PRIMARY (deployed setting)"
    ts = time.time()
    try:
        p1, n_new = probs_for(leak, 512)
        finish(key, role, 512, leak, p1, time.time() - ts, n_new)
    except OutOfTime:
        not_run(key, role, 512, f"time budget ({args.budget:.0f}s) exhausted")

    # ---- 2. reconstruction @256
    key, role = "2_reconstruction_256", "verification of rebuilt split (as trained)"
    recon_p = None
    ts = time.time()
    try:
        recon_p, n_new = probs_for(recon, 256)
        finish(key, role, 256, recon, recon_p, time.time() - ts, n_new)
        correct = results[key]["metrics"]["correct"]
        ok = (correct == E.NOTEBOOK_CORRECT and len(recon) == E.NOTEBOOK_TOTAL)
        results[key]["reconstruction_check"] = {"expected_correct": E.NOTEBOOK_CORRECT, "expected_n": E.NOTEBOOK_TOTAL,
                                                "got_correct": correct, "got_n": len(recon), "match": ok}
        print(f"    reconstruction check: got {correct}/{len(recon)} vs notebook {E.NOTEBOOK_CORRECT}/{E.NOTEBOOK_TOTAL} -> {'MATCH' if ok else 'MISMATCH'}", flush=True)
    except OutOfTime:
        not_run(key, role, 256, f"time budget ({args.budget:.0f}s) exhausted")

    # ---- 3. contaminated 3,590 (reuses the reconstruction predictions: 256 tokens)
    key, role = "3_contaminated_256_reused", "context only: ~52% of rows duplicate training text"
    if recon_p is not None:
        finish(key, role, 256, recon, recon_p, 0.0, 0, "predictions reused from evaluation 2 (identical rows)")
    else:
        not_run(key, role, 256, "depends on evaluation 2, which did not finish")

    # ---- 4. 5,341 additional neutral rows (specificity / FPR only)
    key, role = "4_goat101_unseen_neutral_5341_512", "context only: single class -> specificity and false-positive rate"
    ts = time.time()
    try:
        p1, n_new = probs_for(distinct_goat, 512)
        by_norm = {E.norm(it[2]): float(p) for it, p in zip(distinct_goat, p1)}
        expanded = [("G", k, t, y) for k, t, y in goat_all]
        pe = np.array([by_norm[E.norm(t)] for _, _, t, _ in expanded])
        finish(key, role, 512, expanded, pe, time.time() - ts, n_new,
               f"{len(distinct_goat)} distinct texts inferred; every duplicate row gets its text's prediction")
        m = results[key]["metrics"]
        results[key]["specificity"] = m["TN"] / m["n"]; results[key]["false_positive_rate"] = m["FP"] / m["n"]
        d = np.array([by_norm[E.norm(it[2])] for it in distinct_goat]) >= 0.5
        results[key]["distinct_texts"] = {"n": len(distinct_goat), "false_positives": int(d.sum()), "specificity": float(1 - d.mean())}
    except OutOfTime:
        not_run(key, role, 512, f"time budget ({args.budget:.0f}s) exhausted")

    meta = {"status": "PHASE 2 TIME-BOXED RUN", "budget_seconds": args.budget, "total_seconds": round(time.time() - t0, 1),
            "bootstrap_resamples": B, "model_sha256": E.sha256_file(os.path.join(E.MODEL_DIR, "model.safetensors")),
            "versions": {"python": sys.version.split()[0], "torch": torch.__version__, "transformers": transformers.__version__,
                         "scikit-learn": sklearn.__version__, "numpy": np.__version__},
            "device": "cpu", "torch_threads": torch.get_num_threads(), "dataset_info": info,
            "reused_predictions": "256-token predictions from predictions_prelim.csv (same model/text/max_length)"}
    E.os.makedirs(E.OUT_DIR, exist_ok=True)
    pcsv = os.path.join(E.OUT_DIR, "predictions_phase2.csv")
    with open(pcsv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["eval", "source", "row_id", "text_sha1", "label", "pred", "p_manipulative"])
        w.writerows(pred_rows)
    json.dump({"meta": meta, "evaluations": results}, open(os.path.join(E.OUT_DIR, "metrics_phase2.json"), "w", encoding="utf-8"), indent=1)
    with open(os.path.join(E.OUT_DIR, "metrics_phase2_summary.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["eval", "status", "max_length", "n", "TN", "FP", "FN", "TP", "accuracy", "precision_manipulative",
                    "recall_manipulative", "f1_manipulative", "seconds"])
        for k, r in results.items():
            if r["status"] != "PASS":
                w.writerow([k, r["status"], r["max_length"]] + [""] * 10); continue
            m = r["metrics"]; b = m["binary_manipulative"]
            w.writerow([k, "PASS", r["max_length"], m["n"], m["TN"], m["FP"], m["FN"], m["TP"], m["accuracy"],
                        b["precision"], b["recall"], b["f1"], r["seconds"]])
    print(f"\ntotal {meta['total_seconds']}s -> evaluation/results/*_phase2.*", flush=True)


if __name__ == "__main__":
    main()
