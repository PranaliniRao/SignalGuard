"""Extend the saved 50-sample orchestration evaluation to 65 samples."""

from __future__ import annotations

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
EVALUATION_DIR = Path(__file__).resolve().parent
EXTENSION_DIR = EVALUATION_DIR / "extension_to_65"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(EVALUATION_DIR) not in sys.path:
    sys.path.insert(0, str(EVALUATION_DIR))

import run_text_evaluation as base


SEED = 42
BASE_SAMPLE_COUNT = 50
TARGET_SAMPLE_COUNT = 65
ADDITIONAL_LABEL_COUNTS = {0: 7, 1: 8}
MAX_RUNTIME_SECONDS = 90 * 60
FINALIZE_RESERVE_SECONDS = 120
MAX_429_RETRIES = 3
MAX_WAIT_SECONDS = 60 * 60

BASE_METRICS = EVALUATION_DIR / "metrics.json"
BASE_PREDICTIONS = EVALUATION_DIR / "predictions.csv"
ADDITIONAL_SAMPLES = EXTENSION_DIR / "additional_samples.csv"
EXTENDED_PREDICTIONS = EXTENSION_DIR / "predictions.csv"
EXTENDED_METRICS = EXTENSION_DIR / "metrics.json"
CONFUSION_FIGURE = EXTENSION_DIR / "confusion_matrices.png"
PERFORMANCE_TABLE = EXTENSION_DIR / "performance_table.png"


class EvaluationStop(Exception):
    """A controlled stop caused by quota limits or the runtime deadline."""


def read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as source:
        return json.load(source)


def atomic_write_json(path: Path, value: dict[str, Any]) -> None:
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temp_path, path)


def read_csv(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames:
            raise ValueError(f"{path.name} has no CSV header.")
        return list(reader), list(reader.fieldnames)


def atomic_write_csv(path: Path, rows: list[dict[str, str]], fields: list[str]) -> None:
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with temp_path.open("w", encoding="utf-8-sig", newline="") as destination:
        writer = csv.DictWriter(destination, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        destination.flush()
        os.fsync(destination.fileno())
    os.replace(temp_path, path)


def wait_for_base_evaluation() -> dict[str, Any]:
    print(
        "Waiting for the existing 50-sample evaluation to finish. "
        "No models, API clients, or output files are touched while waiting.",
        flush=True,
    )
    last_message_at = 0.0
    stable_signature = None
    stable_since = None

    while True:
        try:
            metrics = read_json(BASE_METRICS)
            completed = int(metrics.get("completed_sample_count", 0))
            failed = int(metrics.get("failed_sample_count", 0))
            selected = int(metrics.get("selected_sample_count", 0))
            not_attempted = metrics.get("not_attempted_sample_ids", [])
            ready = (
                metrics.get("status") == "complete"
                and selected == BASE_SAMPLE_COUNT
                and completed == BASE_SAMPLE_COUNT
                and failed == 0
                and not not_attempted
                and BASE_PREDICTIONS.is_file()
            )
            if ready:
                signature = (
                    BASE_METRICS.stat().st_mtime_ns,
                    BASE_METRICS.stat().st_size,
                    BASE_PREDICTIONS.stat().st_mtime_ns,
                    BASE_PREDICTIONS.stat().st_size,
                )
                if signature != stable_signature:
                    stable_signature = signature
                    stable_since = time.monotonic()
                elif stable_since is not None and time.monotonic() - stable_since >= 30:
                    print("The 50-sample results are complete and stable.", flush=True)
                    return metrics
            else:
                stable_signature = None
                stable_since = None
        except (OSError, ValueError, json.JSONDecodeError):
            completed = 0
            selected = BASE_SAMPLE_COUNT

        now = time.monotonic()
        if now - last_message_at >= 30:
            print(
                f"Existing evaluation progress: {completed}/{selected} complete. "
                "Waiting for 50/50 with no failures.",
                flush=True,
            )
            last_message_at = now
        time.sleep(10)


def expected_additional_samples(
    test_rows: list[dict[str, str]], original_selected: list[dict[str, str]]
) -> list[dict[str, str]]:
    original_sources = {str(row["source_row"]) for row in original_selected}
    original_keys = set().union(*(base.text_keys(row) for row in original_selected))
    remaining = [
        row
        for row in test_rows
        if str(row.get("source_row", "")) not in original_sources
        and not (base.text_keys(row) & original_keys)
    ]
    if len(remaining) != 248:
        raise ValueError(
            f"Expected 248 test rows after excluding the original 50; found {len(remaining)}."
        )

    grouped = {
        label: [row for row in remaining if base.label_number(row["label"]) == label]
        for label in (0, 1)
    }
    if len(grouped[0]) != 124 or len(grouped[1]) != 124:
        raise ValueError(f"Unexpected remaining class counts: {len(grouped[0])}, {len(grouped[1])}.")

    rng = random.Random(SEED)
    picked = []
    for label in (0, 1):
        picked.extend(rng.sample(grouped[label], ADDITIONAL_LABEL_COUNTS[label]))
    rng.shuffle(picked)

    return [
        {
            "sample_id": f"test-{index:03d}",
            "source_row": str(row["source_row"]),
            "gold_label": str(base.label_number(row["label"])),
            "text": row["text"],
        }
        for index, row in enumerate(picked, start=BASE_SAMPLE_COUNT + 1)
    ]


def load_or_create_additional_samples(
    expected: list[dict[str, str]],
) -> list[dict[str, str]]:
    if ADDITIONAL_SAMPLES.exists():
        existing, _ = read_csv(ADDITIONAL_SAMPLES)
        projection = [
            (row.get("sample_id"), row.get("source_row"), row.get("gold_label"), row.get("text"))
            for row in existing
        ]
        expected_projection = [
            (row["sample_id"], row["source_row"], row["gold_label"], row["text"])
            for row in expected
        ]
        if projection != expected_projection:
            raise ValueError("Saved additional_samples.csv does not match the fixed seed-42 selection.")
        return existing

    atomic_write_csv(
        ADDITIONAL_SAMPLES,
        expected,
        ["sample_id", "source_row", "gold_label", "text"],
    )
    return expected


def verify_all_65(
    test_rows: list[dict[str, str]],
    original_selected: list[dict[str, str]],
    additional: list[dict[str, str]],
) -> dict[str, Any]:
    combined = original_selected + additional
    if len(combined) != TARGET_SAMPLE_COUNT:
        raise ValueError(f"Expected {TARGET_SAMPLE_COUNT} selected rows.")
    if len({row["sample_id"] for row in combined}) != TARGET_SAMPLE_COUNT:
        raise ValueError("The combined 65-sample selection has duplicate sample IDs.")
    distribution = {
        str(label): sum(base.label_number(row["gold_label"]) == label for row in combined)
        for label in (0, 1)
    }
    if distribution != {"0": 32, "1": 33}:
        raise ValueError(f"Unexpected 65-sample class distribution: {distribution}.")

    test_by_source = {str(row.get("source_row", "")): row for row in test_rows}
    if any(str(row["source_row"]) not in test_by_source for row in combined):
        raise ValueError("At least one selected source_row is absent from test.csv.")
    if any(
        row["text"] != test_by_source[str(row["source_row"])]["text"]
        or base.label_number(row["gold_label"])
        != base.label_number(test_by_source[str(row["source_row"])]["label"])
        for row in combined
    ):
        raise ValueError("A selected row does not match its test.csv source row.")

    selected_sources = {str(row["source_row"]) for row in combined}
    selected_keys = set().union(*(base.text_keys(row) for row in combined))
    if len(selected_sources) != TARGET_SAMPLE_COUNT:
        raise ValueError("Selected source rows are not unique.")

    overlap = {}
    source_overlap = {}
    for name, path in (("training", base.TRAIN_CSV), ("validation", base.VALIDATION_CSV)):
        if not path.is_file():
            raise FileNotFoundError(f"Saved {name} split unavailable: {path}")
        rows = base.read_split(path)
        keys = set().union(*(base.text_keys(row) for row in rows))
        sources = {str(row.get("source_row", "")) for row in rows if row.get("source_row")}
        overlap[name] = len(selected_keys & keys)
        source_overlap[name] = len(selected_sources & sources)
        if overlap[name] or source_overlap[name]:
            raise ValueError(f"Selected samples overlap the saved {name} split.")

    return {
        "test_split_rows": len(test_rows),
        "test_split_class_distribution": {
            str(label): sum(base.label_number(row["label"]) == label for row in test_rows)
            for label in (0, 1)
        },
        "selected_sample_count": TARGET_SAMPLE_COUNT,
        "selected_class_distribution": distribution,
        "additional_sample_count": len(additional),
        "additional_class_distribution": {"0": 7, "1": 8},
        "seed": SEED,
        "saved_splits_available": True,
        "training_text_overlap_count": overlap["training"],
        "validation_text_overlap_count": overlap["validation"],
        "training_source_row_overlap_count": source_overlap["training"],
        "validation_source_row_overlap_count": source_overlap["validation"],
        "independence_verified": True,
    }


def load_prediction_checkpoint(
    original_rows: list[dict[str, str]],
) -> tuple[dict[str, dict[str, str]], list[str]]:
    base_rows, base_fields = read_csv(BASE_PREDICTIONS)
    base_by_id = {row["sample_id"]: row for row in base_rows}
    expected_ids = {row["sample_id"] for row in original_rows}
    if set(base_by_id) != expected_ids:
        raise ValueError("The finished base predictions.csv does not contain exactly the original 50 IDs.")
    if any(not base.is_classification_eligible(row) for row in base_rows):
        raise ValueError("The original 50 predictions are not all complete and eligible.")

    if EXTENDED_PREDICTIONS.exists():
        saved_rows, saved_fields = read_csv(EXTENDED_PREDICTIONS)
        saved_by_id = {row["sample_id"]: row for row in saved_rows}
        for sample_id, original in base_by_id.items():
            saved = saved_by_id.get(sample_id)
            if saved is not None and any(
                saved.get(key, "") != original.get(key, "") for key in base_fields
            ):
                raise ValueError(f"Saved baseline prediction {sample_id} differs from the original CSV.")
        records = {row["sample_id"]: row for row in saved_rows}
        fields = list(dict.fromkeys(base_fields + saved_fields + base.PREDICTION_FIELDS))
    else:
        records = dict(base_by_id)
        fields = list(dict.fromkeys(base_fields + base.PREDICTION_FIELDS))
    for sample_id, row in base_by_id.items():
        records.setdefault(sample_id, row)
    return records, fields


def api_summary(api_usage: dict[str, Any]) -> dict[str, Any]:
    usage = {
        "credential_check": api_usage.get(
            "credential_check", {"status": "verified_by_base_evaluation"}
        ),
        "requests": api_usage.get("requests", []),
        "retry_waits": api_usage.get("retry_waits", []),
    }
    return base.api_usage_summary(usage)


def latency_summary(records: dict[str, dict[str, str]]) -> dict[str, Any]:
    values = []
    for row in records.values():
        try:
            values.append(float(row["latency_seconds"]))
        except (KeyError, TypeError, ValueError):
            continue
    values.sort()
    if not values:
        return {"samples_with_measured_latency": 0}
    middle = len(values) // 2
    median = (
        values[middle]
        if len(values) % 2
        else (values[middle - 1] + values[middle]) / 2
    )
    return {
        "samples_with_measured_latency": len(values),
        "total_seconds": sum(values),
        "mean_seconds": sum(values) / len(values),
        "median_seconds": median,
        "max_seconds": max(values),
    }


def distribution(rows: list[dict[str, str]]) -> dict[str, int]:
    return {
        "0": sum(base.label_number(row["gold_label"]) == 0 for row in rows),
        "1": sum(base.label_number(row["gold_label"]) == 1 for row in rows),
    }


def make_report(
    records: dict[str, dict[str, str]],
    selected: list[dict[str, str]],
    split_status: dict[str, Any],
    provenance: dict[str, Any],
    api_usage: dict[str, Any],
    started_at: str,
    stop_reason: str,
) -> dict[str, Any]:
    ordered = [records[row["sample_id"]] for row in selected if row["sample_id"] in records]
    completed = [row for row in ordered if base.is_classification_eligible(row)]
    failed = [row for row in ordered if not base.is_classification_eligible(row)]
    degraded = [
        row
        for row in failed
        if row.get("judge_status", "").lower() == "degraded"
        or row.get("meta_judge_status", "").lower() == "degraded"
        or row.get("integrity_status", "").lower() == "degraded"
    ]
    degraded_ids = {row["sample_id"] for row in degraded}
    incomplete = [row for row in failed if row["sample_id"] not in degraded_ids]

    stage_metrics = {}
    for prediction_field, stage_name in (
        ("roberta_prediction", "RoBERTa"),
        ("judge_prediction", "Judge"),
        ("meta_judge_prediction", "Meta-Judge"),
    ):
        stage_metrics[stage_name] = base.calculate_metrics(completed, prediction_field)
        stage_metrics[stage_name]["coverage_of_selected"] = (
            stage_metrics[stage_name]["n"] / len(selected) if selected else 0.0
        )

    not_attempted = [row for row in selected if row["sample_id"] not in records]
    return {
        "evaluation": "SignalGuard end-to-end text orchestration evaluation, extended to 65",
        "status": "complete" if len(completed) == TARGET_SAMPLE_COUNT else "partial",
        "started_at_utc": started_at,
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "maximum_extension_runtime_seconds": MAX_RUNTIME_SECONDS,
        "stop_reason": stop_reason or None,
        "selected_sample_count": len(selected),
        "completed_sample_count": len(completed),
        "recorded_sample_count": len(ordered),
        "failed_sample_count": len(failed),
        "failed_samples": [
            {
                "sample_id": row["sample_id"],
                "source_row": row["source_row"],
                "sample_status": row.get("sample_status", ""),
                "failure_reason": row.get("failure_reason", ""),
                "unavailable_agents": row.get("unavailable_agents", ""),
            }
            for row in failed
        ],
        "incomplete_sample_count": len(incomplete),
        "degraded_sample_count": len(degraded),
        "degraded_sample_ids": [row["sample_id"] for row in degraded],
        "not_attempted_sample_ids": [row["sample_id"] for row in not_attempted],
        "class_mapping": {"0": "Neutral / non-manipulative", "1": "Manipulative"},
        "class_distribution": {
            "selected": distribution(selected),
            "completed": distribution(completed),
            "failed": distribution(failed),
            "not_attempted": distribution(not_attempted),
        },
        "split_verification": split_status,
        "model_and_dataset": provenance,
        "latency": latency_summary(records),
        "api_usage": api_summary(api_usage),
        "stage_metrics": stage_metrics,
        "metric_positive_class": "Manipulative (label 1)",
    }


def save_figures(report: dict[str, Any], records: dict[str, dict[str, str]], selected: list[dict[str, str]]) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    completed = [
        records[row["sample_id"]]
        for row in selected
        if row["sample_id"] in records
        and base.is_classification_eligible(records[row["sample_id"]])
    ]
    figure, axes = plt.subplots(1, 3, figsize=(14.5, 5.2), constrained_layout=True)
    image = None
    labels = ("Non-manipulative", "Manipulative")
    for axis, (field, stage_name) in zip(axes, base.STAGES):
        counts = np.zeros((2, 2), dtype=int)
        for row in completed:
            counts[base.label_number(row["gold_label"]), int(row[field])] += 1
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
            for predicted in (0, 1):
                if total:
                    percentage = normalized[truth, predicted]
                    annotation = f"{percentage:.1f}%\n({counts[truth, predicted]}/{total})"
                    color = "white" if percentage >= 55 else "#172033"
                else:
                    annotation = "N/A\n(0 samples)"
                    color = "#606b7a"
                axis.text(predicted, truth, annotation, ha="center", va="center", color=color, fontsize=10)
    figure.suptitle(
        f"SignalGuard held-out text evaluation — {report['completed_sample_count']}/65 complete",
        fontsize=14,
        fontweight="bold",
    )
    if image is not None:
        figure.colorbar(image, ax=axes, shrink=0.82, label="Row-normalized percentage")
    temp_path = CONFUSION_FIGURE.with_suffix(".png.tmp")
    figure.savefig(temp_path, format="png", dpi=300, bbox_inches="tight")
    os.replace(temp_path, CONFUSION_FIGURE)
    plt.close(figure)

    columns = ("Pipeline stage", "N", "Accuracy", "Precision", "Recall", "F1-score")
    table_rows = []
    for stage_name in ("RoBERTa", "Judge", "Meta-Judge"):
        result = report["stage_metrics"][stage_name]
        values = [
            f"{result[key]:.1%}" if result[key] is not None else "N/A"
            for key in ("accuracy", "precision", "recall", "f1")
        ]
        table_rows.append([stage_name, str(result["n"]), *values])
    figure, axis = plt.subplots(figsize=(11.5, 2.7))
    axis.axis("off")
    table = axis.table(
        cellText=table_rows,
        colLabels=columns,
        cellLoc="center",
        colLoc="center",
        loc="center",
        colWidths=(0.22, 0.08, 0.17, 0.18, 0.17, 0.17),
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
        f"SignalGuard end-to-end performance — {report['completed_sample_count']}/65 complete",
        fontsize=12,
        fontweight="bold",
        pad=18,
    )
    temp_path = PERFORMANCE_TABLE.with_suffix(".png.tmp")
    figure.savefig(temp_path, format="png", dpi=300, bbox_inches="tight")
    os.replace(temp_path, PERFORMANCE_TABLE)
    plt.close(figure)


def save_checkpoint(
    records: dict[str, dict[str, str]],
    fields: list[str],
    selected: list[dict[str, str]],
    split_status: dict[str, Any],
    provenance: dict[str, Any],
    api_usage: dict[str, Any],
    started_at: str,
    stop_reason: str,
) -> dict[str, Any]:
    ordered_records = [
        records[row["sample_id"]]
        for row in selected
        if row["sample_id"] in records
    ]
    atomic_write_csv(EXTENDED_PREDICTIONS, ordered_records, fields)
    report = make_report(
        records, selected, split_status, provenance, api_usage, started_at, stop_reason
    )
    atomic_write_json(EXTENDED_METRICS, report)
    save_figures(report, records, selected)
    return report


def run_extension() -> int:
    started_at = datetime.now(timezone.utc).isoformat()
    run_started = time.monotonic()
    inference_deadline = run_started + MAX_RUNTIME_SECONDS - FINALIZE_RESERVE_SECONDS
    stop_reason = ""
    records: dict[str, dict[str, str]] = {}
    fields: list[str] = list(base.PREDICTION_FIELDS)
    selected: list[dict[str, str]] = []
    split_status: dict[str, Any] = {}
    provenance: dict[str, Any] = {}
    api_usage: dict[str, Any] = {
        "credential_check": {"status": "verified_by_base_evaluation"},
        "requests": [],
        "retry_waits": [],
    }
    llm_state = {"stopped": False, "reason": "", "current_sample_id": "setup"}

    try:
        base_metrics = wait_for_base_evaluation()
        original_selected = base.load_selection()
        if len(original_selected) != BASE_SAMPLE_COUNT:
            raise ValueError("The saved original selection does not contain exactly 50 samples.")
        original_predictions, original_fields = read_csv(BASE_PREDICTIONS)
        if len(original_predictions) != BASE_SAMPLE_COUNT:
            raise ValueError("The saved base predictions do not contain exactly 50 rows.")

        test_rows = base.read_split(base.TEST_CSV)
        expected_additional = expected_additional_samples(test_rows, original_selected)
        EXTENSION_DIR.mkdir(parents=True, exist_ok=True)
        additional = load_or_create_additional_samples(expected_additional)
        selected = original_selected + additional
        split_status = verify_all_65(test_rows, original_selected, additional)

        records, fields = load_prediction_checkpoint(original_selected)
        fields = list(dict.fromkeys(fields + base.PREDICTION_FIELDS))
        existing_extension_metrics = (
            read_json(EXTENDED_METRICS) if EXTENDED_METRICS.is_file() else {}
        )
        if existing_extension_metrics.get("api_usage"):
            api_usage = existing_extension_metrics["api_usage"]
        elif base_metrics.get("api_usage"):
            api_usage = json.loads(json.dumps(base_metrics["api_usage"]))
        api_usage.setdefault("requests", [])
        api_usage.setdefault("retry_waits", [])
        api_usage.setdefault("credential_check", {"status": "verified_by_base_evaluation"})

        provenance = {
            "test_csv_sha256": base.sha256_file(base.TEST_CSV),
            "training_csv_sha256": base.sha256_file(base.TRAIN_CSV),
            "validation_csv_sha256": base.sha256_file(base.VALIDATION_CSV),
            "roberta_model_dir": str(base.MODEL_DIR),
            "roberta_config_sha256": base.sha256_file(base.MODEL_DIR / "config.json"),
            "roberta_weights_sha256": base.sha256_file(base.MODEL_DIR / "model.safetensors"),
            "production_pipeline": "orchestrator.analyze(text), text input only",
            "llm_model": "openai/gpt-oss-120b",
            "provider": "existing Groq integration",
            "local_models_loaded_once_in_extension_process": True,
            "sample_processing": "sequential; only test-051 through test-065",
            "base_evaluation_metrics": str(BASE_METRICS),
            "base_evaluation_completed_count": base_metrics["completed_sample_count"],
        }

        from dotenv import load_dotenv

        load_dotenv(dotenv_path=ROOT / ".env", override=True)
        if not os.getenv("GROQ_API_KEY"):
            raise EvaluationStop("GROQ_API_KEY is unavailable in the project .env.")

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
                    "purpose": "production_pipeline",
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
                    request["status_code"] = base.exception_status_code(error)
                    request["status"] = (
                        "rate_limited" if base.is_rate_limit(error) else "failed"
                    )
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
                print("[Extension] Existing Groq client ready; key is not displayed.")
            return llm_service._client

        def reset_aware_call(prompt: str) -> str:
            retries = 0
            while True:
                if llm_state["stopped"]:
                    raise EvaluationStop(llm_state["reason"])
                if time.monotonic() >= inference_deadline:
                    llm_state["stopped"] = True
                    llm_state["reason"] = "90-minute extension runtime limit reached."
                    raise EvaluationStop(llm_state["reason"])
                try:
                    return original_call_llm(prompt)
                except Exception as error:
                    if not base.is_rate_limit(error):
                        raise
                    if base.is_daily_quota_exhausted(error):
                        llm_state["stopped"] = True
                        llm_state["reason"] = "Groq daily quota exhausted; stopped safely."
                        raise EvaluationStop(llm_state["reason"]) from None
                    if retries >= MAX_429_RETRIES:
                        llm_state["stopped"] = True
                        llm_state["reason"] = "Transient HTTP 429 retry limit reached."
                        raise EvaluationStop(llm_state["reason"]) from None

                    provider_wait = base.retry_after_seconds(error)
                    wait_seconds = provider_wait if provider_wait is not None else 5.0 * (2**retries)
                    wait_seconds = max(1.0, wait_seconds)
                    remaining = inference_deadline - time.monotonic()
                    if wait_seconds > MAX_WAIT_SECONDS or wait_seconds >= remaining:
                        llm_state["stopped"] = True
                        llm_state["reason"] = "Rate-limit reset wait exceeds the safe runtime window."
                        raise EvaluationStop(llm_state["reason"]) from None
                    retries += 1
                    api_usage["retry_waits"].append(
                        {
                            "sample_id": llm_state["current_sample_id"],
                            "seconds": math.ceil(wait_seconds),
                            "source": (
                                "provider_reset_header"
                                if provider_wait is not None
                                else "bounded_backoff"
                            ),
                        }
                    )
                    print(
                        f"[Extension] HTTP 429; waiting {math.ceil(wait_seconds)} seconds "
                        f"before retry {retries}/{MAX_429_RETRIES}.",
                        flush=True,
                    )
                    time.sleep(math.ceil(wait_seconds))

        llm_service._get_client = get_single_attempt_client
        llm_service.call_llm = reset_aware_call
        base_agent.call_llm = reset_aware_call

        if time.monotonic() >= inference_deadline:
            raise EvaluationStop("Extension runtime limit reached before model loading.")
        import orchestrator

        existing_extension = {
            row["sample_id"]
            for row in additional
            if row["sample_id"] in records
            and base.is_classification_eligible(records[row["sample_id"]])
        }
        print(
            f"Starting extension only: {len(additional)} additional samples; "
            f"{len(existing_extension)} already complete.",
            flush=True,
        )

        for sample in additional:
            previous = records.get(sample["sample_id"])
            if previous and base.is_classification_eligible(previous):
                continue
            if time.monotonic() >= inference_deadline:
                stop_reason = "90-minute extension runtime limit reached."
                break

            print(f"Evaluating {sample['sample_id']}...", flush=True)
            sample_started = time.perf_counter()
            request_start = len(api_usage["requests"])
            llm_state["current_sample_id"] = sample["sample_id"]
            try:
                analysis = orchestrator.analyze(sample["text"])
                predictions = base.collect_predictions(analysis)
                failed_reasons = [
                    stage
                    for field, stage in (
                        ("roberta_prediction", "RoBERTa"),
                        ("judge_prediction", "Judge"),
                        ("meta_judge_prediction", "Meta-Judge"),
                    )
                    if predictions[field] not in {"0", "1"}
                ]
                if predictions["judge_status"].lower() in {"error", "degraded", "inconclusive"}:
                    failed_reasons.append("Judge status " + predictions["judge_status"])
                if predictions["meta_judge_status"].lower() in {"error", "degraded", "inconclusive"}:
                    failed_reasons.append("Meta-Judge status " + predictions["meta_judge_status"])
                if predictions["integrity_status"] != "complete":
                    failed_reasons.append("pipeline integrity " + predictions["integrity_status"])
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
                sample_requests = api_usage["requests"][request_start:]
                row = {
                    **sample,
                    **predictions,
                    "latency_seconds": f"{time.perf_counter() - sample_started:.3f}",
                    "api_request_count": str(len(sample_requests)),
                    "prompt_tokens": str(
                        sum(int(request.get("prompt_tokens") or 0) for request in sample_requests)
                    ),
                    "completion_tokens": str(
                        sum(int(request.get("completion_tokens") or 0) for request in sample_requests)
                    ),
                    "total_tokens": str(
                        sum(int(request.get("total_tokens") or 0) for request in sample_requests)
                    ),
                    "sample_status": (
                        "complete" if not failed_reasons else ("degraded" if degraded else "incomplete")
                    ),
                    "failure_reason": "; ".join(failed_reasons),
                }
            except Exception as error:
                sample_requests = api_usage["requests"][request_start:]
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
                    "api_request_count": str(len(sample_requests)),
                    "prompt_tokens": str(
                        sum(int(request.get("prompt_tokens") or 0) for request in sample_requests)
                    ),
                    "completion_tokens": str(
                        sum(int(request.get("completion_tokens") or 0) for request in sample_requests)
                    ),
                    "total_tokens": str(
                        sum(int(request.get("total_tokens") or 0) for request in sample_requests)
                    ),
                    "sample_status": "incomplete",
                    "failure_reason": f"pipeline_exception:{type(error).__name__}",
                }
                print(
                    f"[Extension] {sample['sample_id']} failed with {type(error).__name__}.",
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

            report = save_checkpoint(
                records,
                fields,
                selected,
                split_status,
                provenance,
                api_usage,
                started_at,
                stop_reason,
            )
            print(
                f"Saved {report['completed_sample_count']}/65 complete; "
                f"{report['failed_sample_count']} incomplete/degraded.",
                flush=True,
            )
            if llm_state["stopped"]:
                break

    except KeyboardInterrupt:
        stop_reason = "Extension interrupted by user; saved completed predictions."
        print(f"\n{stop_reason}", flush=True)
    except EvaluationStop as error:
        stop_reason = str(error)
        print(f"[Extension] {stop_reason}", flush=True)
    except Exception as error:
        stop_reason = f"extension_error:{type(error).__name__}"
        if isinstance(error, (ValueError, FileNotFoundError, OSError)):
            stop_reason += ":" + str(error)
        print(f"[Extension] Stopped: {stop_reason}", flush=True)
    finally:
        if selected and split_status and records:
            report = save_checkpoint(
                records,
                fields,
                selected,
                split_status,
                provenance,
                api_usage,
                started_at,
                stop_reason,
            )
            print(
                f"Final extension results: {report['completed_sample_count']}/65 completed; "
                f"{report['failed_sample_count']} incomplete/degraded; "
                f"{len(report['not_attempted_sample_ids'])} not attempted.",
                flush=True,
            )
            if report["failed_samples"]:
                print(
                    "Incomplete/degraded IDs: "
                    + ", ".join(row["sample_id"] for row in report["failed_samples"]),
                    flush=True,
                )
            print(f"Extension outputs: {EXTENSION_DIR}", flush=True)

    return 0 if not stop_reason else 1


if __name__ == "__main__":
    sys.exit(run_extension())
