"""Resumable, time-boxed text evaluation using the production SignalGuard pipeline."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import random
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
RETRAINED_DATA_DIR = ROOT.parent / "SignalGuard_Retraining" / "dataset"
TEST_CSV = RETRAINED_DATA_DIR / "test.csv"
TRAIN_CSV = RETRAINED_DATA_DIR / "train.csv"
VALIDATION_CSV = RETRAINED_DATA_DIR / "validation.csv"
MODEL_DIR = ROOT / "ai_models" / "roberta"
SELECTION_CSV = OUTPUT_DIR / "selected_samples.csv"
PREDICTIONS_CSV = OUTPUT_DIR / "predictions.csv"
METRICS_JSON = OUTPUT_DIR / "metrics.json"
CONFUSION_FIGURE = OUTPUT_DIR / "confusion_matrices.png"
PERFORMANCE_TABLE = OUTPUT_DIR / "performance_table.png"

SEED = 42
SAMPLES_PER_CLASS = 25
MAX_RUNTIME_SECONDS = 90 * 60
FINALIZE_RESERVE_SECONDS = 120
MAX_429_RETRIES = 3
MAX_WAIT_SECONDS = 60 * 60
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".gif"}

STAGES = (
    ("roberta", "RoBERTa"),
    ("judge", "Judge"),
    ("meta_judge", "Meta-Judge"),
)
PREDICTION_FIELDS = [
    "sample_id",
    "source_row",
    "gold_label",
    "text",
    "roberta_prediction",
    "judge_prediction",
    "meta_judge_prediction",
    "judge_status",
    "meta_judge_status",
    "integrity_status",
    "specialist_agents_available",
    "specialist_agents_total",
    "unavailable_agents",
    "latency_seconds",
    "api_request_count",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "sample_status",
    "failure_reason",
]


class EvaluationStop(Exception):
    """A controlled stop caused by quota limits or the evaluation deadline."""


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def read_split(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames or not {"text", "label"}.issubset(reader.fieldnames):
            raise ValueError(f"{path.name} must contain text and label columns.")
        return [dict(row) for row in reader]


def label_number(value: str) -> int:
    normalized = str(value).strip().lower()
    if normalized in {"0", "neutral", "non_manipulative", "non-manipulative"}:
        return 0
    if normalized in {"1", "manipulative", "manipulation"}:
        return 1
    raise ValueError(f"Unrecognized dataset label: {value!r}")


def text_keys(row: dict[str, str]) -> set[str]:
    keys = {normalize_text(row.get("text", ""))}
    supplied_normalized = normalize_text(row.get("normalized", ""))
    if supplied_normalized:
        keys.add(supplied_normalized)
    keys.discard("")
    return keys


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def deterministic_selection(test_rows: list[dict[str, str]]) -> list[dict[str, str]]:
    grouped: dict[int, list[dict[str, str]]] = {0: [], 1: []}
    for row in test_rows:
        grouped[label_number(row["label"])].append(row)
    for label, rows in grouped.items():
        if len(rows) < SAMPLES_PER_CLASS:
            raise ValueError(
                f"Test split has only {len(rows)} rows for label {label}; "
                f"{SAMPLES_PER_CLASS} are required."
            )

    rng = random.Random(SEED)
    chosen = []
    for label in (0, 1):
        chosen.extend(rng.sample(grouped[label], SAMPLES_PER_CLASS))
    rng.shuffle(chosen)

    selected = []
    for index, row in enumerate(chosen, start=1):
        selected.append(
            {
                "sample_id": f"test-{index:03d}",
                "source_row": str(row.get("source_row", "")),
                "gold_label": str(label_number(row["label"])),
                "text": row["text"],
            }
        )
    return selected


def write_selection(rows: list[dict[str, str]]) -> None:
    temp_path = SELECTION_CSV.with_suffix(".csv.tmp")
    with temp_path.open("w", encoding="utf-8-sig", newline="") as destination:
        writer = csv.DictWriter(destination, fieldnames=["sample_id", "source_row", "gold_label", "text"])
        writer.writeheader()
        writer.writerows(rows)
        destination.flush()
        os.fsync(destination.fileno())
    os.replace(temp_path, SELECTION_CSV)


def load_selection() -> list[dict[str, str]]:
    with SELECTION_CSV.open("r", encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    expected_fields = {"sample_id", "source_row", "gold_label", "text"}
    if not rows or not expected_fields.issubset(rows[0]):
        raise ValueError(f"{SELECTION_CSV} is missing required selected-sample columns.")
    return rows


def verify_label_mapping() -> dict[str, Any]:
    config_path = MODEL_DIR / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    id_to_label = {str(key): str(value).strip().lower() for key, value in config["id2label"].items()}
    label_to_id = {str(key).strip().lower(): int(value) for key, value in config["label2id"].items()}
    if id_to_label.get("0") != "neutral" or id_to_label.get("1") != "manipulative":
        raise ValueError(f"Unexpected RoBERTa id2label mapping: {id_to_label}")
    if label_to_id.get("neutral") != 0 or label_to_id.get("manipulative") != 1:
        raise ValueError(f"Unexpected RoBERTa label2id mapping: {label_to_id}")
    return {"0": "Neutral / non-manipulative", "1": "Manipulative"}


def verify_selection_and_splits(
    selected: list[dict[str, str]], test_rows: list[dict[str, str]]
) -> dict[str, Any]:
    expected = deterministic_selection(test_rows)
    expected_projection = [
        (r["sample_id"], r["source_row"], r["gold_label"], r["text"]) for r in expected
    ]
    selected_projection = [
        (
            row["sample_id"],
            str(row["source_row"]),
            str(label_number(row["gold_label"])),
            row["text"],
        )
        for row in selected
    ]
    if selected_projection != expected_projection:
        raise ValueError(
            "selected_samples.csv does not match the seed-42 stratified selection "
            "from the current exported test.csv."
        )
    if len(selected) != 50 or len({row["sample_id"] for row in selected}) != 50:
        raise ValueError("Selected dataset must contain exactly 50 unique sample IDs.")

    distribution = {
        str(label): sum(label_number(row["gold_label"]) == label for row in selected)
        for label in (0, 1)
    }
    if distribution != {"0": 25, "1": 25}:
        raise ValueError(f"Selected class distribution is not 25/25: {distribution}")
    image_like = [
        row["sample_id"]
        for row in selected
        if os.path.splitext(row["text"])[1].lower() in IMAGE_EXTENSIONS
    ]
    if image_like:
        raise ValueError(
            "Selected text would be routed to production image analysis: "
            + ", ".join(image_like)
        )

    selected_keys = set().union(*(text_keys(row) for row in selected))
    selected_sources = {str(row["source_row"]) for row in selected if row.get("source_row")}
    split_status: dict[str, Any] = {
        "test_split_rows": len(test_rows),
        "test_split_class_distribution": {
            str(label): sum(label_number(row["label"]) == label for row in test_rows)
            for label in (0, 1)
        },
        "selected_class_distribution": distribution,
        "seed": SEED,
        "selected_per_class": SAMPLES_PER_CLASS,
        "saved_splits_available": True,
        "training_text_overlap_count": None,
        "validation_text_overlap_count": None,
        "training_source_row_overlap_count": None,
        "validation_source_row_overlap_count": None,
        "independence_verified": False,
    }

    overlap_counts = {}
    source_overlap_counts = {}
    for split_name, split_path in (("training", TRAIN_CSV), ("validation", VALIDATION_CSV)):
        if not split_path.is_file():
            split_status["saved_splits_available"] = False
            split_status[f"{split_name}_split_available"] = False
            split_status[f"{split_name}_overlap_verification"] = (
                f"Not verifiable: saved {split_name} split is unavailable."
            )
            continue
        rows = read_split(split_path)
        split_keys = set().union(*(text_keys(row) for row in rows))
        overlap_counts[split_name] = len(selected_keys & split_keys)
        split_sources = {str(row.get("source_row", "")) for row in rows if row.get("source_row")}
        source_overlap_counts[split_name] = len(selected_sources & split_sources)
        split_status[f"{split_name}_split_available"] = True
        split_status[f"{split_name}_split_rows"] = len(rows)
        split_status[f"{split_name}_overlap_verification"] = (
            "verified_no_overlap"
            if overlap_counts[split_name] == 0 and source_overlap_counts[split_name] == 0
            else "overlap_detected"
        )

    for split_name in ("training", "validation"):
        split_status[f"{split_name}_text_overlap_count"] = overlap_counts.get(split_name)
        split_status[f"{split_name}_source_row_overlap_count"] = source_overlap_counts.get(split_name)

    if split_status["saved_splits_available"]:
        split_status["independence_verified"] = all(
            overlap_counts.get(name) == 0 and source_overlap_counts.get(name) == 0
            for name in ("training", "validation")
        )
    return split_status


def write_predictions(rows: dict[str, dict[str, str]]) -> None:
    temp_path = PREDICTIONS_CSV.with_suffix(".csv.tmp")
    with temp_path.open("w", encoding="utf-8-sig", newline="") as destination:
        writer = csv.DictWriter(destination, fieldnames=PREDICTION_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows.values())
        destination.flush()
        os.fsync(destination.fileno())
    os.replace(temp_path, PREDICTIONS_CSV)


def read_predictions() -> dict[str, dict[str, str]]:
    if not PREDICTIONS_CSV.exists():
        return {}
    with PREDICTIONS_CSV.open("r", encoding="utf-8-sig", newline="") as source:
        rows = list(csv.DictReader(source))
    saved = {}
    for row in rows:
        sample_id = row.get("sample_id", "")
        if not sample_id or sample_id in saved:
            raise ValueError("Existing predictions.csv has a missing or duplicate sample_id.")
        if sample_id not in {item["sample_id"] for item in load_selection()}:
            raise ValueError(f"Existing predictions.csv contains unknown sample ID {sample_id!r}.")
        saved[sample_id] = {field: row.get(field, "") for field in PREDICTION_FIELDS}
    return saved


def binary_prediction(value: Any, positive_values: set[str]) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    normalized = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    if normalized in positive_values:
        return "1"
    if normalized in {"non_manipulative", "no_manipulation", "neutral", "benign", "0"}:
        return "0"
    return ""


def collect_predictions(analysis: dict[str, Any]) -> dict[str, str]:
    roberta = analysis.get("roberta_output") or {}
    judge = analysis.get("judge") or {}
    meta = analysis.get("meta_judge") or {}
    agents = analysis.get("agents") or {}
    agents = agents if isinstance(agents, dict) else {}
    unavailable_agents = [
        str(name)
        for name, result in agents.items()
        if not isinstance(result, dict)
        or result.get("available") is not True
        or result.get("status") == "error"
        or "error" in result
    ]
    integrity = analysis.get("integrity") or {}
    roberta_value = roberta.get("is_manipulative")
    if not isinstance(roberta_value, bool):
        roberta_value = roberta.get("label")
    return {
        "roberta_prediction": binary_prediction(
            roberta_value, {"manipulative", "manipulation", "1"}
        ),
        "judge_prediction": binary_prediction(
            judge.get("decision"), {"manipulation", "manipulative", "1"}
        ),
        "meta_judge_prediction": binary_prediction(
            meta.get("final_decision"), {"manipulation", "manipulative", "1"}
        ),
        "judge_status": str(judge.get("status", "ok")),
        "meta_judge_status": str(meta.get("status", "ok")),
        "integrity_status": str(integrity.get("status", "missing")),
        "specialist_agents_available": str(len(agents) - len(unavailable_agents)),
        "specialist_agents_total": str(len(agents)),
        "unavailable_agents": ",".join(unavailable_agents),
    }


def is_classification_eligible(row: dict[str, str]) -> bool:
    if row.get("sample_status") != "complete":
        return False
    if not all(row.get(f"{stage}_prediction") in {"0", "1"} for stage, _ in STAGES):
        return False
    failure_statuses = {"error", "degraded", "inconclusive", "failed", "pipeline_exception"}
    if row.get("judge_status", "ok").lower() in failure_statuses:
        return False
    if row.get("meta_judge_status", "ok").lower() in failure_statuses:
        return False
    if row.get("integrity_status") not in {"", "complete"}:
        return False
    if row.get("specialist_agents_total"):
        if row.get("specialist_agents_total") != row.get("specialist_agents_available"):
            return False
    return True


def calculate_metrics(rows: list[dict[str, str]], prediction_field: str) -> dict[str, Any]:
    counts = {"tn": 0, "fp": 0, "fn": 0, "tp": 0}
    usable = 0
    for row in rows:
        prediction = row.get(prediction_field, "")
        if prediction not in {"0", "1"}:
            continue
        gold = label_number(row["gold_label"])
        pred = int(prediction)
        usable += 1
        if gold == 0 and pred == 0:
            counts["tn"] += 1
        elif gold == 0 and pred == 1:
            counts["fp"] += 1
        elif gold == 1 and pred == 0:
            counts["fn"] += 1
        else:
            counts["tp"] += 1

    tn, fp, fn, tp = counts["tn"], counts["fp"], counts["fn"], counts["tp"]
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    specificity = tn / (tn + fp) if tn + fp else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "n": usable,
        "accuracy": (tp + tn) / usable if usable else None,
        "precision": precision if usable else None,
        "recall": recall if usable else None,
        "f1": f1 if usable else None,
        "balanced_accuracy": (recall + specificity) / 2 if usable else None,
        "specificity": specificity if usable else None,
        "confusion_matrix_counts_true_rows_predicted_columns_0_1": [[tn, fp], [fn, tp]],
    }


def build_report(
    records: dict[str, dict[str, str]],
    selected: list[dict[str, str]],
    split_status: dict[str, Any],
    provenance: dict[str, Any],
    api_usage: dict[str, Any],
    started_at: str,
    stop_reason: str,
) -> dict[str, Any]:
    ordered = [records[item["sample_id"]] for item in selected if item["sample_id"] in records]
    completed = [row for row in ordered if is_classification_eligible(row)]
    failed = [
        {
            "sample_id": row["sample_id"],
            "source_row": row["source_row"],
            "reason": row.get("failure_reason") or "one_or_more_pipeline_stages_unavailable",
        }
        for row in ordered
        if not is_classification_eligible(row)
    ]
    degraded = [
        row
        for row in ordered
        if row.get("judge_status", "").lower() == "degraded"
        or row.get("meta_judge_status", "").lower() == "degraded"
        or row.get("integrity_status", "").lower() == "degraded"
    ]
    degraded_ids = {row["sample_id"] for row in degraded}
    incomplete = [row for row in failed if row["sample_id"] not in degraded_ids]
    metrics = {}
    for field, stage_name in (
        ("roberta_prediction", "RoBERTa"),
        ("judge_prediction", "Judge"),
        ("meta_judge_prediction", "Meta-Judge"),
    ):
        metrics[stage_name] = calculate_metrics(completed, field)
        metrics[stage_name]["coverage_of_selected"] = metrics[stage_name]["n"] / len(selected) if selected else 0.0

    def class_distribution(rows: list[dict[str, str]]) -> dict[str, int]:
        return {
            "0": sum(label_number(row["gold_label"]) == 0 for row in rows),
            "1": sum(label_number(row["gold_label"]) == 1 for row in rows),
        }

    measured_latencies = []
    for row in ordered:
        try:
            measured_latencies.append(float(row["latency_seconds"]))
        except (KeyError, TypeError, ValueError):
            continue
    measured_latencies.sort()
    latency_summary = {
        "samples_with_measured_latency": len(measured_latencies),
        "total_seconds": sum(measured_latencies),
        "mean_seconds": (
            sum(measured_latencies) / len(measured_latencies) if measured_latencies else None
        ),
        "median_seconds": (
            measured_latencies[len(measured_latencies) // 2]
            if measured_latencies and len(measured_latencies) % 2
            else (
                (measured_latencies[len(measured_latencies) // 2 - 1]
                 + measured_latencies[len(measured_latencies) // 2]) / 2
                if measured_latencies
                else None
            )
        ),
        "max_seconds": max(measured_latencies) if measured_latencies else None,
    }

    return {
        "evaluation": "SignalGuard standalone automated text evaluation",
        "status": "complete" if len(completed) == len(selected) else "partial",
        "started_at_utc": started_at,
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "maximum_runtime_seconds": MAX_RUNTIME_SECONDS,
        "stop_reason": stop_reason or None,
        "selected_sample_count": len(selected),
        "completed_sample_count": len(completed),
        "recorded_sample_count": len(ordered),
        "failed_sample_count": len(failed),
        "failed_samples": failed,
        "incomplete_sample_count": len(incomplete),
        "incomplete_samples": [
            {
                "sample_id": row["sample_id"],
                "source_row": row["source_row"],
                "reason": row.get("failure_reason") or "incomplete_pipeline_response",
                "unavailable_agents": row.get("unavailable_agents", ""),
            }
            for row in incomplete
        ],
        "degraded_sample_count": len(degraded),
        "degraded_samples": [
            {
                "sample_id": row["sample_id"],
                "source_row": row["source_row"],
                "reason": row.get("failure_reason") or "degraded_pipeline_response",
            }
            for row in degraded
        ],
        "not_attempted_sample_ids": [
            item["sample_id"] for item in selected if item["sample_id"] not in records
        ],
        "class_mapping": {"0": "Neutral / non-manipulative", "1": "Manipulative"},
        "class_distribution": {
            "selected": class_distribution(selected),
            "completed": class_distribution(completed),
            "failed": class_distribution([row for row in ordered if not is_classification_eligible(row)]),
            "not_attempted": class_distribution(
                [item for item in selected if item["sample_id"] not in records]
            ),
        },
        "split_verification": split_status,
        "model_and_dataset": provenance,
        "latency": latency_summary,
        "api_usage": api_usage,
        "stage_metrics": metrics,
        "metric_positive_class": "Manipulative (label 1)",
    }


def save_figures(report: dict[str, Any], records: dict[str, dict[str, str]], selected: list[dict[str, str]]) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    ordered = [
        records[item["sample_id"]]
        for item in selected
        if item["sample_id"] in records and is_classification_eligible(records[item["sample_id"]])
    ]
    labels = ("Non-manipulative", "Manipulative")
    figure, axes = plt.subplots(1, 3, figsize=(14.5, 5.2), constrained_layout=True)
    for axis, (field, stage_name) in zip(
        axes,
        (
            ("roberta_prediction", "RoBERTa"),
            ("judge_prediction", "Judge"),
            ("meta_judge_prediction", "Meta-Judge"),
        ),
    ):
        counts = np.zeros((2, 2), dtype=int)
        for row in ordered:
            prediction = row.get(field, "")
            if prediction in {"0", "1"}:
                counts[label_number(row["gold_label"]), int(prediction)] += 1
        normalized = np.full((2, 2), np.nan, dtype=float)
        for truth in (0, 1):
            total = int(counts[truth].sum())
            if total:
                normalized[truth] = counts[truth] * (100.0 / total)
        image = axis.imshow(np.ma.masked_invalid(normalized), cmap="Blues", vmin=0, vmax=100)
        axis.set_title(f"{stage_name}\n(n={int(counts.sum())})", fontsize=12, fontweight="bold")
        axis.set_xticks((0, 1), labels=labels, rotation=20, ha="right")
        axis.set_yticks((0, 1), labels=labels)
        axis.set_xlabel("Predicted label")
        axis.set_ylabel("True label")
        axis.set_xticks(np.arange(-0.5, 2, 1), minor=True)
        axis.set_yticks(np.arange(-0.5, 2, 1), minor=True)
        axis.grid(which="minor", color="white", linewidth=2)
        axis.tick_params(which="minor", bottom=False, left=False)
        for truth in (0, 1):
            total = int(counts[truth].sum())
            for pred in (0, 1):
                if total:
                    pct = normalized[truth, pred]
                    color = "white" if pct >= 55 else "#172033"
                    annotation = f"{pct:.1f}%\n({counts[truth, pred]}/{total})"
                else:
                    color = "#606b7a"
                    annotation = "N/A\n(0 samples)"
                axis.text(pred, truth, annotation, ha="center", va="center", color=color, fontsize=10)
    split_label = (
        "verified held-out text evaluation"
        if report["split_verification"].get("independence_verified")
        else "text evaluation (split independence unverified)"
    )
    figure.suptitle(
        f"SignalGuard {split_label} — {report['completed_sample_count']}/"
        f"{report['selected_sample_count']} complete",
        fontsize=14,
        fontweight="bold",
    )
    figure.colorbar(image, ax=axes, shrink=0.82, label="Row-normalized percentage")
    figure.savefig(CONFUSION_FIGURE, dpi=300, bbox_inches="tight")
    plt.close(figure)

    stage_metrics = report["stage_metrics"]
    columns = (
        "Pipeline stage",
        "N",
        "Accuracy",
        "Precision",
        "Recall",
        "F1-score",
        "Balanced accuracy",
        "Specificity",
    )
    table_rows = []
    for stage_name in ("RoBERTa", "Judge", "Meta-Judge"):
        result = stage_metrics[stage_name]
        formatted = [
            f"{result[key]:.1%}" if result[key] is not None else "N/A"
            for key in (
                "accuracy",
                "precision",
                "recall",
                "f1",
                "balanced_accuracy",
                "specificity",
            )
        ]
        table_rows.append([stage_name, str(result["n"]), *formatted])

    figure, axis = plt.subplots(figsize=(14.2, 2.7))
    axis.axis("off")
    table = axis.table(
        cellText=table_rows,
        colLabels=columns,
        cellLoc="center",
        colLoc="center",
        loc="center",
        colWidths=(0.16, 0.05, 0.11, 0.11, 0.1, 0.1, 0.19, 0.13),
    )
    table.auto_set_font_size(False)
    table.set_fontsize(10)
    table.scale(1, 1.65)
    for (row, _), cell in table.get_celld().items():
        cell.set_edgecolor("#c8d0dc")
        if row == 0:
            cell.set_facecolor("#1f3a5f")
            cell.get_text().set_color("white")
            cell.get_text().set_weight("bold")
        elif row % 2:
            cell.set_facecolor("#f1f5f9")
    axis.set_title(
        "SignalGuard text-evaluation performance\n"
        f"Completed end-to-end samples: {report['completed_sample_count']} of {report['selected_sample_count']}",
        fontsize=12,
        fontweight="bold",
        pad=18,
    )
    figure.savefig(PERFORMANCE_TABLE, dpi=300, bbox_inches="tight")
    plt.close(figure)


def save_outputs(
    records: dict[str, dict[str, str]],
    selected: list[dict[str, str]],
    split_status: dict[str, Any],
    provenance: dict[str, Any],
    api_usage: dict[str, Any],
    started_at: str,
    stop_reason: str,
) -> dict[str, Any]:
    write_predictions(records)
    report = build_report(
        records, selected, split_status, provenance, api_usage, started_at, stop_reason
    )
    temp_path = METRICS_JSON.with_suffix(".json.tmp")
    temp_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temp_path, METRICS_JSON)
    save_figures(report, records, selected)
    return report


def exception_chain(error: BaseException) -> list[BaseException]:
    chain = []
    current: BaseException | None = error
    while current is not None and current not in chain:
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def is_rate_limit(error: BaseException) -> bool:
    return any(
        getattr(item, "status_code", None) == 429
        or getattr(getattr(item, "response", None), "status_code", None) == 429
        for item in exception_chain(error)
    )


def provider_error_text(error: BaseException) -> str:
    fragments = []
    for item in exception_chain(error):
        body = getattr(item, "body", None)
        if isinstance(body, dict):
            detail = body.get("error", body)
            if isinstance(detail, dict):
                fragments.extend(str(detail.get(key, "")) for key in ("message", "code", "type"))
        fragments.append(str(item))
    return " ".join(fragments).lower()


def is_daily_quota_exhausted(error: BaseException) -> bool:
    message = provider_error_text(error)
    daily = any(term in message for term in ("per day", "daily", "tpd", "tokens/day", "requests/day"))
    exhausted = any(term in message for term in ("limit", "quota", "exceed", "reached"))
    return daily and exhausted


def retry_after_seconds(error: BaseException) -> float | None:
    headers = {}
    for item in exception_chain(error):
        candidate = getattr(item, "headers", None)
        if candidate:
            headers.update({str(key).lower(): str(value) for key, value in candidate.items()})
        response = getattr(item, "response", None)
        candidate = getattr(response, "headers", None)
        if candidate:
            headers.update({str(key).lower(): str(value) for key, value in candidate.items()})
    for header in ("retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
        value = headers.get(header)
        if not value:
            continue
        try:
            return max(0.0, float(value))
        except ValueError:
            duration = re.fullmatch(
                r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(?:(\d+(?:\.\d+)?)s)?",
                value.strip().lower(),
            )
            if duration and any(duration.groups()):
                hours, minutes, seconds = (float(part or 0) for part in duration.groups())
                return hours * 3600 + minutes * 60 + seconds
    return None


def exception_status_code(error: BaseException) -> int | None:
    for item in exception_chain(error):
        status = getattr(item, "status_code", None)
        if status is None:
            status = getattr(getattr(item, "response", None), "status_code", None)
        try:
            if status is not None:
                return int(status)
        except (TypeError, ValueError):
            continue
    return None


def api_usage_summary(usage: dict[str, Any]) -> dict[str, Any]:
    requests = usage["requests"]
    latencies = [float(request["latency_seconds"]) for request in requests]
    token_fields = ("prompt_tokens", "completion_tokens", "total_tokens")
    reported = {
        field: sum(int(request.get(field) or 0) for request in requests)
        for field in token_fields
    }
    return {
        "provider": "Groq",
        "model": "openai/gpt-oss-120b",
        "credential_check": usage["credential_check"],
        "request_count": len(requests),
        "successful_request_count": sum(request["status"] == "success" for request in requests),
        "failed_request_count": sum(request["status"] != "success" for request in requests),
        "rate_limit_response_count": sum(request.get("status_code") == 429 for request in requests),
        "token_usage": {
            **reported,
            "requests_with_usage_reported": sum(
                request.get("total_tokens") is not None for request in requests
            ),
        },
        "latency_seconds": {
            "total": sum(latencies),
            "mean": sum(latencies) / len(latencies) if latencies else None,
            "max": max(latencies) if latencies else None,
        },
        "retry_wait_count": len(usage["retry_waits"]),
        "retry_waits": usage["retry_waits"],
        "requests": requests,
    }


def prepare_only() -> None:
    if not TEST_CSV.is_file():
        raise FileNotFoundError(f"Exported held-out test split not found: {TEST_CSV}")
    test_rows = read_split(TEST_CSV)
    mapping = verify_label_mapping()
    selected = deterministic_selection(test_rows)
    write_selection(selected)
    verification = verify_selection_and_splits(selected, test_rows)
    print(json.dumps({"class_mapping": mapping, "split_verification": verification}, indent=2))
    if (
        verification["saved_splits_available"]
        and not verification["independence_verified"]
    ):
        raise ValueError("The selected dataset did not pass saved-split independence verification.")
    if not verification["saved_splits_available"]:
        print(
            "WARNING: saved train/validation splits are unavailable; "
            "independent held-out status cannot be verified.",
            flush=True,
        )
    print(f"Prepared {len(selected)} selected rows at {SELECTION_CSV}")


def run_evaluation() -> int:
    run_started = time.monotonic()
    inference_deadline = run_started + MAX_RUNTIME_SECONDS - FINALIZE_RESERVE_SECONDS
    started_at = datetime.now(timezone.utc).isoformat()
    stop_reason = ""
    records: dict[str, dict[str, str]] = {}
    selected: list[dict[str, str]] = []
    split_status: dict[str, Any] = {}
    provenance: dict[str, Any] = {}
    llm_state = {
        "stopped": False,
        "reason": "",
        "current_sample_id": "setup",
    }
    api_usage: dict[str, Any] = {
        "credential_check": {"status": "not_started"},
        "requests": [],
        "retry_waits": [],
    }

    try:
        test_rows = read_split(TEST_CSV)
        selected = load_selection()
        label_mapping = verify_label_mapping()
        split_status = verify_selection_and_splits(selected, test_rows)
        if (
            split_status["saved_splits_available"]
            and not split_status["independence_verified"]
        ):
            raise ValueError(
                "Selected samples are not verified independent of saved train/validation splits."
            )
        if not split_status["saved_splits_available"]:
            print(
                "WARNING: saved train/validation splits are unavailable; "
                "independent held-out status cannot be verified.",
                flush=True,
            )

        provenance = {
            "test_csv_sha256": sha256_file(TEST_CSV),
            "training_csv_sha256": sha256_file(TRAIN_CSV) if TRAIN_CSV.is_file() else None,
            "validation_csv_sha256": (
                sha256_file(VALIDATION_CSV) if VALIDATION_CSV.is_file() else None
            ),
            "roberta_model_dir": str(MODEL_DIR),
            "roberta_config_sha256": sha256_file(MODEL_DIR / "config.json"),
            "roberta_weights_sha256": sha256_file(MODEL_DIR / "model.safetensors"),
            "label_mapping": label_mapping,
            "production_pipeline": "orchestrator.analyze(text), text input only",
            "llm_model": "openai/gpt-oss-120b",
            "provider": "existing Groq integration",
            "local_models_loaded_once": True,
            "sample_processing": "sequential",
        }

        records = read_predictions()
        expected_by_id = {row["sample_id"]: row for row in selected}
        for sample_id, previous in records.items():
            source = expected_by_id[sample_id]
            if previous.get("source_row") != source["source_row"] or previous.get("text") != source["text"]:
                raise ValueError(f"Saved result for {sample_id} does not match selected_samples.csv.")

        from dotenv import load_dotenv

        load_dotenv(dotenv_path=ROOT / ".env", override=True)
        if not os.getenv("GROQ_API_KEY"):
            api_usage["credential_check"] = {
                "status": "failed",
                "failure_category": "key_not_available_in_project_env",
            }
            raise EvaluationStop("GROQ_API_KEY is unavailable in the project .env; evaluation stopped.")

        import services.llm_service as llm_service
        import agents.base as base_agent
        from groq import Groq

        original_call_llm = llm_service.call_llm
        original_get_client = llm_service._get_client

        def instrument_client(client):
            endpoint = client.chat.completions
            original_create = endpoint.create

            def tracked_create(*args, **kwargs):
                request = {
                    "sample_id": llm_state["current_sample_id"],
                    "purpose": (
                        "credential_preflight"
                        if llm_state["current_sample_id"] == "api_key_preflight"
                        else "production_pipeline"
                    ),
                    "model": kwargs.get("model", "openai/gpt-oss-120b"),
                    "status": "started",
                    "status_code": None,
                    "latency_seconds": 0.0,
                    "prompt_tokens": None,
                    "completion_tokens": None,
                    "total_tokens": None,
                }
                api_usage["requests"].append(request)
                request_started = time.perf_counter()
                try:
                    response = original_create(*args, **kwargs)
                    request["status"] = "success"
                    usage = getattr(response, "usage", None)
                    for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
                        value = getattr(usage, field, None) if usage is not None else None
                        request[field] = int(value) if value is not None else None
                    return response
                except Exception as error:
                    request["status_code"] = exception_status_code(error)
                    request["status"] = "rate_limited" if is_rate_limit(error) else "failed"
                    raise
                finally:
                    request["latency_seconds"] = round(
                        time.perf_counter() - request_started, 4
                    )

            endpoint.create = tracked_create
            return client

        def get_single_attempt_client():
            if llm_service._client is None:
                api_key = os.getenv("GROQ_API_KEY")
                if not api_key:
                    return original_get_client()
                llm_service._client = instrument_client(
                    Groq(api_key=api_key, max_retries=0, timeout=30.0)
                )
                print("[Evaluation] Existing Groq client initialized with bounded request timeout.")
            return llm_service._client

        def reset_aware_call(prompt: str) -> str:
            retries = 0
            while True:
                if llm_state["stopped"]:
                    raise EvaluationStop(llm_state["reason"])
                if time.monotonic() >= inference_deadline:
                    llm_state["stopped"] = True
                    llm_state["reason"] = "90-minute runtime limit reached; finalization reserve started."
                    raise EvaluationStop(llm_state["reason"])
                try:
                    return original_call_llm(prompt)
                except Exception as error:
                    if not is_rate_limit(error):
                        raise
                    if is_daily_quota_exhausted(error):
                        llm_state["stopped"] = True
                        llm_state["reason"] = "Groq daily quota exhausted; stopped safely."
                        raise EvaluationStop(llm_state["reason"]) from None
                    if retries >= MAX_429_RETRIES:
                        llm_state["stopped"] = True
                        llm_state["reason"] = "Transient HTTP 429 retry limit reached; stopped safely."
                        raise EvaluationStop(llm_state["reason"]) from None

                    reset_wait = retry_after_seconds(error)
                    wait_seconds = reset_wait if reset_wait is not None else (5.0 * (2**retries))
                    wait_seconds = max(wait_seconds, 1.0)
                    if wait_seconds > MAX_WAIT_SECONDS:
                        llm_state["stopped"] = True
                        llm_state["reason"] = (
                            "Rate-limit reset window exceeds the bounded one-hour retry wait."
                        )
                        raise EvaluationStop(llm_state["reason"]) from None
                    remaining = inference_deadline - time.monotonic()
                    if wait_seconds >= remaining:
                        llm_state["stopped"] = True
                        llm_state["reason"] = (
                            "Rate-limit reset wait exceeds the remaining evaluation runtime."
                        )
                        raise EvaluationStop(llm_state["reason"]) from None
                    retries += 1
                    llm_state["retry_waits"] = llm_state.get("retry_waits", 0) + 1
                    api_usage["retry_waits"].append(
                        {
                            "sample_id": llm_state["current_sample_id"],
                            "seconds": math.ceil(wait_seconds),
                            "source": "provider_reset_header" if reset_wait is not None else "bounded_backoff",
                        }
                    )
                    print(
                        f"[Evaluation] HTTP 429; waiting {math.ceil(wait_seconds)} seconds "
                        f"before retry {retries}/{MAX_429_RETRIES}.",
                        flush=True,
                    )
                    time.sleep(math.ceil(wait_seconds))

        llm_service._get_client = get_single_attempt_client
        llm_service.call_llm = reset_aware_call
        base_agent.call_llm = reset_aware_call

        llm_state["current_sample_id"] = "api_key_preflight"
        api_usage["credential_check"] = {"status": "running"}
        try:
            reset_aware_call("Reply with exactly: OK")
        except EvaluationStop as error:
            api_usage["credential_check"] = {
                "status": "quota_exhausted" if "quota" in str(error).lower() else "stopped",
            }
            raise
        except Exception as error:
            status_code = exception_status_code(error)
            api_usage["credential_check"] = {
                "status": "failed",
                "failure_category": (
                    "authentication_or_authorization"
                    if status_code in (401, 403)
                    else "provider_request_failed"
                ),
                "http_status_code": status_code,
            }
            raise EvaluationStop(
                "Groq API credential preflight failed; evaluation stopped safely."
            ) from None
        else:
            api_usage["credential_check"] = {"status": "passed"}
            print("[Evaluation] Groq API key verified successfully (secret not displayed).")
        finally:
            llm_state["current_sample_id"] = "setup"

        if time.monotonic() >= inference_deadline:
            raise EvaluationStop(
                "90-minute runtime limit reached during setup; finalization reserve started."
            )
        import orchestrator

        print(
            f"Starting sequential evaluation: {len(selected)} selected samples; "
            f"{sum(row.get('sample_status') == 'complete' for row in records.values())} already complete.",
            flush=True,
        )
        for sample in selected:
            previous = records.get(sample["sample_id"])
            if previous and previous.get("sample_status") == "complete":
                continue
            if time.monotonic() >= inference_deadline:
                stop_reason = "90-minute runtime limit reached; finalization reserve started."
                break

            print(
                f"Evaluating {sample['sample_id']} "
                f"({len(records) + 1}/{len(selected)})...",
                flush=True,
            )
            sample_started = time.perf_counter()
            request_start = len(api_usage["requests"])
            llm_state["current_sample_id"] = sample["sample_id"]
            try:
                analysis = orchestrator.analyze(sample["text"])
                predictions = collect_predictions(analysis)
                failed_reasons = [
                    name
                    for field, name in (
                        ("roberta_prediction", "RoBERTa"),
                        ("judge_prediction", "Judge"),
                        ("meta_judge_prediction", "Meta-Judge"),
                    )
                    if predictions[field] not in {"0", "1"}
                ]
                if predictions["judge_status"].lower() in {
                    "error", "degraded", "inconclusive"
                }:
                    failed_reasons.append("Judge status " + predictions["judge_status"])
                if predictions["meta_judge_status"].lower() in {
                    "error", "degraded", "inconclusive"
                }:
                    failed_reasons.append("Meta-Judge status " + predictions["meta_judge_status"])
                if predictions["integrity_status"] != "complete":
                    failed_reasons.append(
                        "pipeline integrity " + predictions["integrity_status"]
                    )
                if (
                    predictions["specialist_agents_total"] != "8"
                    or predictions["specialist_agents_available"] != "8"
                ):
                    failed_reasons.append("not all eight specialist agents completed")
                degraded = (
                    predictions["judge_status"].lower() == "degraded"
                    or predictions["meta_judge_status"].lower() == "degraded"
                    or predictions["integrity_status"].lower() == "degraded"
                )
                request_rows = api_usage["requests"][request_start:]
                row = {
                    **sample,
                    **predictions,
                    "latency_seconds": f"{time.perf_counter() - sample_started:.3f}",
                    "api_request_count": str(len(request_rows)),
                    "prompt_tokens": str(
                        sum(int(request.get("prompt_tokens") or 0) for request in request_rows)
                    ),
                    "completion_tokens": str(
                        sum(int(request.get("completion_tokens") or 0) for request in request_rows)
                    ),
                    "total_tokens": str(
                        sum(int(request.get("total_tokens") or 0) for request in request_rows)
                    ),
                    "sample_status": (
                        "complete" if not failed_reasons else ("degraded" if degraded else "incomplete")
                    ),
                    "failure_reason": "; ".join(failed_reasons),
                }
            except Exception as error:
                request_rows = api_usage["requests"][request_start:]
                row = {
                    **sample,
                    "roberta_prediction": "",
                    "judge_prediction": "",
                    "meta_judge_prediction": "",
                    "judge_status": "pipeline_exception",
                    "meta_judge_status": "pipeline_exception",
                    "integrity_status": "pipeline_exception",
                    "specialist_agents_available": "",
                    "specialist_agents_total": "",
                    "unavailable_agents": "",
                    "latency_seconds": f"{time.perf_counter() - sample_started:.3f}",
                    "api_request_count": str(len(request_rows)),
                    "prompt_tokens": str(
                        sum(int(request.get("prompt_tokens") or 0) for request in request_rows)
                    ),
                    "completion_tokens": str(
                        sum(int(request.get("completion_tokens") or 0) for request in request_rows)
                    ),
                    "total_tokens": str(
                        sum(int(request.get("total_tokens") or 0) for request in request_rows)
                    ),
                    "sample_status": "incomplete",
                    "failure_reason": f"pipeline_exception:{type(error).__name__}",
                }
                print(
                    f"[Evaluation] {sample['sample_id']} failed with {type(error).__name__}.",
                    flush=True,
                )
            finally:
                llm_state["current_sample_id"] = "setup"

            records[sample["sample_id"]] = row
            if llm_state["stopped"]:
                row["sample_status"] = (
                    "degraded"
                    if row.get("meta_judge_status") == "degraded"
                    or row.get("integrity_status") == "degraded"
                    else "incomplete"
                )
                row["failure_reason"] = llm_state["reason"]
                stop_reason = llm_state["reason"]
            report = save_outputs(
                records,
                selected,
                split_status,
                provenance,
                api_usage_summary(api_usage),
                started_at,
                stop_reason,
            )
            print(
                f"Saved completed={report['completed_sample_count']}/"
                f"{report['selected_sample_count']}, failed={report['failed_sample_count']}.",
                flush=True,
            )
            if llm_state["stopped"]:
                break
    except KeyboardInterrupt:
        stop_reason = "Interrupted by user; saved completed predictions."
        print(f"\n{stop_reason}", flush=True)
    except EvaluationStop as error:
        stop_reason = str(error)
        print(f"[Evaluation] {stop_reason}", flush=True)
    except Exception as error:
        stop_reason = f"evaluation_setup_or_pipeline_error:{type(error).__name__}"
        if isinstance(error, ModuleNotFoundError):
            stop_reason = f"{stop_reason}:missing_module:{error.name}"
        elif isinstance(error, (ValueError, FileNotFoundError, OSError)):
            stop_reason = f"{stop_reason}:{error}"
        print(f"[Evaluation] Stopped: {stop_reason}", flush=True)
        if not selected and TEST_CSV.is_file() and SELECTION_CSV.is_file():
            try:
                selected = load_selection()
            except (OSError, ValueError):
                selected = []
    finally:
        if selected:
            if not split_status and TEST_CSV.is_file():
                try:
                    split_status = verify_selection_and_splits(selected, read_split(TEST_CSV))
                except (OSError, ValueError):
                    split_status = {
                        "saved_splits_available": False,
                        "independence_verified": False,
                        "verification_error": "Split verification could not be completed.",
                    }
            if not provenance:
                provenance = {
                    "production_pipeline": "orchestrator.analyze(text), text input only",
                    "llm_model": "openai/gpt-oss-120b",
                    "provider": "existing Groq integration",
                }
            report = save_outputs(
                records,
                selected,
                split_status,
                provenance,
                api_usage_summary(api_usage),
                started_at,
                stop_reason,
            )
            print(
                f"Final results: {report['completed_sample_count']}/"
                f"{report['selected_sample_count']} samples complete; "
                f"{report['failed_sample_count']} failed; "
                f"{len(report['not_attempted_sample_ids'])} not attempted.",
                flush=True,
            )
            if report["failed_samples"]:
                failed_ids = ", ".join(item["sample_id"] for item in report["failed_samples"])
                print(f"Failed sample IDs: {failed_ids}", flush=True)
            if report["not_attempted_sample_ids"]:
                print(
                    "Not attempted: " + ", ".join(report["not_attempted_sample_ids"]),
                    flush=True,
                )
            print(f"Outputs: {OUTPUT_DIR}", flush=True)
    return 0 if not stop_reason else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="Create and verify the deterministic 50-row selection without loading models or calling APIs.",
    )
    args = parser.parse_args()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if args.prepare_only:
        prepare_only()
        return 0
    return run_evaluation()


if __name__ == "__main__":
    sys.exit(main())
