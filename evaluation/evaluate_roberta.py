"""
Reproducible held-out evaluation of the trained RoBERTa manipulation classifier.

NO training, NO model/dataset modification. Everything is derived from:
  * ai_models/roberta/            (the deployed classifier, hashed into the results)
  * THE_DATASET.csv               (the notebook's training source; path via --dataset)
  * THE_GOAT101.csv               (only used for its never-trained-on neutral rows; path via --goat)

Test-set definition (documented in the paper):
  The training notebook (BLAH.ipynb, cell 5) split THE_DATASET.csv with
      train_test_split(test_size=0.2, random_state=42, stratify=label)
  -> 14,360 train / 3,590 test.  That split is rebuilt here from row indices.
  "Leak-free" test set = test rows whose whitespace/case-normalised text never occurs in the train
  portion, de-duplicated inside the test portion.

Positive class = manipulative (label 1).  Binary precision / recall / F1 are for that class;
macro and weighted averages are reported separately and labelled as such.

Usage:
  python evaluation/evaluate_roberta.py --dataset <THE_DATASET.csv> --goat <THE_GOAT101.csv>
  python evaluation/evaluate_roberta.py --from-predictions     # recompute every metric from the saved CSV only
"""
import argparse
import csv
import hashlib
import json
import os
import platform
import re
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MODEL_DIR = os.path.join(ROOT, "ai_models", "roberta")
OUT_DIR = os.path.join(HERE, "results")
PRED_CSV = os.path.join(OUT_DIR, "predictions.csv")
METRICS_JSON = os.path.join(OUT_DIR, "metrics.json")
SEED = 42
BOOTSTRAP = 2000
NOTEBOOK_CORRECT, NOTEBOOK_TOTAL = 3370, 3590        # 0.9387186629526463 reported by the notebook (cell 15)

csv.field_size_limit(10**9)


# --------------------------------------------------------------------------- data
def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def read_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rd = csv.reader(f)
        header = next(rd)
        assert header[:2] == ["text", "label"], header
        return [(r[0], int(r[1])) for r in rd]


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 24), b""):
            h.update(block)
    return h.hexdigest()


def build_sets(dataset_path, goat_path):
    from sklearn.model_selection import train_test_split
    rows = read_rows(dataset_path)
    texts = [t for t, _ in rows]
    labels = [y for _, y in rows]
    ids = list(range(len(rows)))
    # Same call as the notebook, but on row indices so every test row stays traceable.
    train_ids, test_ids = train_test_split(ids, test_size=0.2, random_state=SEED, stratify=labels)
    train_norm = {norm(texts[i]) for i in train_ids}

    leak_free, seen = [], set()
    for i in sorted(test_ids):
        n = norm(texts[i])
        if n in train_norm or n in seen:
            continue
        seen.add(n)
        leak_free.append(i)

    goat = read_rows(goat_path)
    base_norm = {norm(t) for t in texts}
    goat_extra, seen_g = [], set()
    for k, (t, y) in enumerate(goat):
        n = norm(t)
        if n not in base_norm and n not in seen_g:
            seen_g.add(n)
            goat_extra.append(k)
    sets = {
        "reconstruction_split_3590": [("D", i, texts[i], labels[i]) for i in sorted(test_ids)],
        "leak_free_unique": [("D", i, texts[i], labels[i]) for i in leak_free],
        "goat101_unseen_neutral_distinct": [("G", k, goat[k][0], goat[k][1]) for k in goat_extra],
    }
    info = {
        "dataset_rows": len(rows), "train_rows": len(train_ids), "test_rows": len(test_ids),
        "dataset_sha256": sha256_file(dataset_path), "goat_sha256": sha256_file(goat_path),
        "test_rows_with_text_also_in_train": sum(1 for i in test_ids if norm(texts[i]) in train_norm),
        "leak_free_rows": len(leak_free),
        "goat_extra_rows_total": sum(1 for t, y in goat if norm(t) not in base_norm),
    }
    return sets, info


# --------------------------------------------------------------------------- model
def predict(items, max_length, batch_size=32):
    """Same tokenizer/model/truncation the service uses (services/roberta_service.py), batched."""
    import torch
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    tok = AutoTokenizer.from_pretrained(MODEL_DIR)
    model = AutoModelForSequenceClassification.from_pretrained(MODEL_DIR).eval()
    order = sorted(range(len(items)), key=lambda k: len(items[k][2]))     # length-sorted: less padding, same logits
    probs = np.zeros((len(items), 2), dtype=np.float64)
    with torch.inference_mode():
        for s in range(0, len(order), batch_size):
            idx = order[s:s + batch_size]
            enc = tok([items[k][2] for k in idx], return_tensors="pt", truncation=True, padding=True, max_length=max_length)
            probs[idx] = torch.softmax(model(**enc).logits, dim=-1).double().numpy()
    return probs


# --------------------------------------------------------------------------- metrics
def confusion(y, p):
    tn = int(np.sum((y == 0) & (p == 0))); fp = int(np.sum((y == 0) & (p == 1)))
    fn = int(np.sum((y == 1) & (p == 0))); tp = int(np.sum((y == 1) & (p == 1)))
    return tn, fp, fn, tp


def prf(tp, fp, fn):
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return prec, rec, f1


def compute_metrics(y, p):
    y = np.asarray(y); p = np.asarray(p)
    n = len(y)
    tn, fp, fn, tp = confusion(y, p)
    out = {"n": n, "n_neutral(0)": int(np.sum(y == 0)), "n_manipulative(1)": int(np.sum(y == 1)),
           "confusion_matrix_rows_true_cols_pred_[0,1]": [[tn, fp], [fn, tp]],
           "TN": tn, "FP": fp, "FN": fn, "TP": tp, "correct": tn + tp,
           "accuracy": (tn + tp) / n if n else None}
    p1, r1, f1_1 = prf(tp, fp, fn)                      # positive class = manipulative
    p0, r0, f1_0 = prf(tn, fn, fp)                      # neutral viewed as positive
    out["binary_manipulative"] = {"precision": p1, "recall": r1, "f1": f1_1}
    out["neutral_class"] = {"precision": p0, "recall": r0, "f1": f1_0, "specificity_of_manipulative": r0}
    n0, n1 = out["n_neutral(0)"], out["n_manipulative(1)"]
    out["macro_avg"] = {"precision": (p0 + p1) / 2, "recall": (r0 + r1) / 2, "f1": (f1_0 + f1_1) / 2}
    out["weighted_avg"] = {"precision": (p0 * n0 + p1 * n1) / n, "recall": (r0 * n0 + r1 * n1) / n,
                           "f1": (f1_0 * n0 + f1_1 * n1) / n} if n else None
    out["balanced_accuracy"] = (r0 + r1) / 2
    return out


def bootstrap_ci(y, p, seed=SEED, b=BOOTSTRAP):
    y = np.asarray(y); p = np.asarray(p)
    rng = np.random.default_rng(seed)
    n = len(y)
    idx = rng.integers(0, n, size=(b, n))
    yy, pp = y[idx], p[idx]
    tp = ((yy == 1) & (pp == 1)).sum(1); fp = ((yy == 0) & (pp == 1)).sum(1)
    fn = ((yy == 1) & (pp == 0)).sum(1); tn = ((yy == 0) & (pp == 0)).sum(1)
    with np.errstate(divide="ignore", invalid="ignore"):
        prec = np.where(tp + fp > 0, tp / (tp + fp), 0.0)
        rec = np.where(tp + fn > 0, tp / (tp + fn), 0.0)
        f1 = np.where(prec + rec > 0, 2 * prec * rec / (prec + rec), 0.0)
    acc = (tp + tn) / n
    lo, hi = 2.5, 97.5
    return {k: [float(np.percentile(v, lo)), float(np.percentile(v, hi))]
            for k, v in (("accuracy", acc), ("precision", prec), ("recall", rec), ("f1", f1))}


def per_class_report(m):
    rows = []
    for name, d, support in (("neutral (0)", m["neutral_class"], m["n_neutral(0)"]),
                             ("manipulative (1)", m["binary_manipulative"], m["n_manipulative(1)"])):
        rows.append(f"{name:<18}{d['precision']:>10.4f}{d['recall']:>10.4f}{d['f1']:>10.4f}{support:>10d}")
    rows.append(f"{'accuracy':<18}{'':>10}{'':>10}{m['accuracy']:>10.4f}{m['n']:>10d}")
    rows.append(f"{'macro avg':<18}{m['macro_avg']['precision']:>10.4f}{m['macro_avg']['recall']:>10.4f}{m['macro_avg']['f1']:>10.4f}{m['n']:>10d}")
    rows.append(f"{'weighted avg':<18}{m['weighted_avg']['precision']:>10.4f}{m['weighted_avg']['recall']:>10.4f}{m['weighted_avg']['f1']:>10.4f}{m['n']:>10d}")
    return "\n".join([f"{'':<18}{'precision':>10}{'recall':>10}{'f1-score':>10}{'support':>10}"] + rows)


# --------------------------------------------------------------------------- orchestration
EVALS = [
    # (key, set name, max_length, role)
    ("A_reconstruction_256", "reconstruction_split_3590", 256, "verification of the rebuilt split (as trained)"),
    ("B_leakfree_512", "leak_free_unique", 512, "PRIMARY (deployed setting: services/roberta_service.py)"),
    ("B2_leakfree_256", "leak_free_unique", 256, "sensitivity (as trained)"),
    ("C_contaminated_512", "reconstruction_split_3590", 512, "context only: 51% of rows duplicate training rows"),
    ("D_goat101_unseen_neutral_512", "goat101_unseen_neutral_distinct", 512, "context only: single class, measures specificity"),
]


def write_predictions(rows):
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(PRED_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["eval", "source", "row_id", "text_sha1", "label", "pred", "p_manipulative"])
        w.writerows(rows)


def metrics_from_csv():
    groups = {}
    with open(PRED_CSV, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            groups.setdefault(r["eval"], ([], []))
            groups[r["eval"]][0].append(int(r["label"])); groups[r["eval"]][1].append(int(r["pred"]))
    return {k: compute_metrics(*v) | {"ci95_bootstrap": bootstrap_ci(*v)} for k, v in groups.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=r"C:\Users\l\OneDrive\Documents\emotion model\THE_DATASET.csv")
    ap.add_argument("--goat", default=r"C:\Users\l\OneDrive\Documents\emotion model\THE_GOAT101.csv")
    ap.add_argument("--from-predictions", action="store_true")
    ap.add_argument("--only", default="", help="comma-separated eval keys to run (default: all)")
    ap.add_argument("--tag", default="", help="suffix for output files, e.g. 'prelim'")
    args = ap.parse_args()

    global PRED_CSV, METRICS_JSON
    if args.tag:
        PRED_CSV = os.path.join(OUT_DIR, f"predictions_{args.tag}.csv")
        METRICS_JSON = os.path.join(OUT_DIR, f"metrics_{args.tag}.json")
    selected = [e for e in EVALS if not args.only or e[0] in args.only.split(",")]
    if not selected:
        sys.exit(f"no eval matches --only={args.only!r}; valid keys: {[e[0] for e in EVALS]}")

    if args.from_predictions:
        recomputed = metrics_from_csv()
        saved = json.load(open(METRICS_JSON, encoding="utf-8"))["evaluations"]
        ok = True
        for k, m in recomputed.items():
            same = all(m[x] == saved[k]["metrics"][x] for x in ("accuracy", "TP", "FP", "FN", "TN", "binary_manipulative", "macro_avg", "weighted_avg"))
            print(f"{k:<34} recomputed == saved metrics: {same}")
            ok &= same
        print("REPRODUCIBLE FROM PREDICTIONS ONLY" if ok else "MISMATCH")
        sys.exit(0 if ok else 1)

    import torch, transformers, sklearn
    t_start = time.time()
    sets, info = build_sets(args.dataset, args.goat)
    print(json.dumps(info, indent=1))
    meta = {
        "model_dir": "ai_models/roberta", "model_sha256": sha256_file(os.path.join(MODEL_DIR, "model.safetensors")),
        "versions": {"python": platform.python_version(), "torch": torch.__version__, "transformers": transformers.__version__,
                     "scikit-learn": sklearn.__version__, "numpy": np.__version__},
        "device": "cpu", "torch_threads": torch.get_num_threads(), "seed": SEED, "bootstrap_resamples": BOOTSTRAP,
        "split": "train_test_split(test_size=0.2, random_state=42, stratify=label) on THE_DATASET.csv row indices",
        "dataset_info": info, "positive_class": "manipulative (label 1)",
    }
    meta["status"] = "COMPLETE" if len(selected) == len(EVALS) else "PRELIMINARY (subset of evaluations: " + ", ".join(e[0] for e in selected) + ")"
    meta["reconstruction_verified"] = "not run" if selected[0][0] != "A_reconstruction_256" else None
    pred_rows, results = [], {}
    for key, set_name, max_len, role in selected:
        items = sets[set_name]
        t0 = time.time()
        probs = predict(items, max_len)
        secs = time.time() - t0
        y = np.array([it[3] for it in items]); p = probs.argmax(1)
        m = compute_metrics(y, p)
        print(f"\n[{key}] n={len(items)} max_length={max_len} ({secs:.1f}s)  acc={m['accuracy']:.4f}  correct={m['correct']}")
        if key == "A_reconstruction_256":
            verified = (m["correct"] == NOTEBOOK_CORRECT and len(items) == NOTEBOOK_TOTAL)
            meta["reconstruction_verified"] = verified
            print(f"   RECONSTRUCTION CHECK: got {m['correct']}/{len(items)} correct; notebook reported {NOTEBOOK_CORRECT}/{NOTEBOOK_TOTAL} -> "
                  f"{'MATCH' if verified else 'MISMATCH'}")
            if not verified:
                results[key] = {"role": role, "set": set_name, "max_length": max_len, "seconds": round(secs, 1), "metrics": m}
                json.dump({"meta": meta, "evaluations": results}, open(METRICS_JSON, "w", encoding="utf-8"), indent=1)
                print("STOPPING: the rebuilt split cannot be confirmed to equal the notebook's test split.")
                sys.exit(2)
        results[key] = {"role": role, "set": set_name, "max_length": max_len, "seconds": round(secs, 1),
                        "metrics": m, "ci95_bootstrap": bootstrap_ci(y, p)}
        for it, pr, pp in zip(items, p, probs[:, 1]):
            pred_rows.append([key, it[0], it[1], hashlib.sha1(it[2].encode("utf-8")).hexdigest()[:12], it[3], int(pr), f"{pp:.6f}"])
    meta["total_seconds"] = round(time.time() - t_start, 1)
    os.makedirs(OUT_DIR, exist_ok=True)
    write_predictions(pred_rows)
    json.dump({"meta": meta, "evaluations": results}, open(METRICS_JSON, "w", encoding="utf-8"), indent=1)
    summary_csv = METRICS_JSON.replace(".json", "_summary.csv")
    with open(summary_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["eval", "max_length", "n", "TN", "FP", "FN", "TP", "accuracy", "precision_manipulative", "recall_manipulative",
                    "f1_manipulative", "macro_f1", "weighted_f1", "balanced_accuracy", "seconds"])
        for k, r in results.items():
            m = r["metrics"]
            w.writerow([k, r["max_length"], m["n"], m["TN"], m["FP"], m["FN"], m["TP"], m["accuracy"],
                        m["binary_manipulative"]["precision"], m["binary_manipulative"]["recall"], m["binary_manipulative"]["f1"],
                        m["macro_avg"]["f1"], m["weighted_avg"]["f1"], m["balanced_accuracy"], r["seconds"]])
    print(f"\nwrote {PRED_CSV}\nwrote {METRICS_JSON}\nwrote {summary_csv}\ntotal {meta['total_seconds']}s")


if __name__ == "__main__":
    main()
