"""
Orchestrator — Digital Manipulation Detector.

Coordinates the Vision, RoBERTa, and Emotion services.
Accepts either a raw text string or an image file path,
routes input through the appropriate services, and returns
a single unified analysis dictionary.

NOT YET IMPLEMENTED:
    - Specialized agents (Intent, Vulnerability, Strategy, etc.)
    - Judge Agent
    - Meta Judge Agent
    - Report generation
"""

import os
import time

from services.vision_service import analyze_image
from services.roberta_service import predict_manipulation
from services.emotion_service import predict_emotion

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

# Supported image extensions for input type detection
_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".gif"}


def _is_image_path(input_value: str) -> bool:
    """Return True if the input string looks like a path to a supported image file."""
    _, ext = os.path.splitext(input_value)
    return ext.lower() in _IMAGE_EXTENSIONS


def _extract_text_from_vision(vision_result: dict) -> str:
    """
    Pull the OCR / descriptive text out of the Vision Service response.

    Tries common key names in order of likelihood. Returns an empty
    string if no text field is found so downstream services still run.
    """
    for key in ("text", "ocr_text", "extracted_text", "description", "content", "result"):
        value = vision_result.get(key)
        if value and isinstance(value, str) and value.strip():
            return value.strip()
    return ""


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def analyze(input_value: str) -> dict:
    """
    Run the full orchestration pipeline on a text string or image path.

    Args:
        input_value: Either a plain text string to analyse, or an absolute
                     / relative path to an image file.

    Returns:
        A dictionary with the following structure::

            {
                "input_type":    "text" | "image",
                "original_input": <the original input_value>,
                "text_analyzed":  <text that was passed to RoBERTa / Emotion>,
                "vision_output":  <dict from Vision Service, or None>,
                "roberta_output": <dict from RoBERTa Service>,
                "emotion_output": <dict from Emotion Service>,
                "timing": {
                    "vision_service":   float | None,
                    "roberta_service":  float,
                    "emotion_service":  float,
                    "total":            float,
                }
            }
    """
    total_start = time.perf_counter()

    print()
    print("=" * 50)
    print("           ORCHESTRATOR — ANALYSIS START")
    print("=" * 50)

    # ----------------------------------------------------------------
    # Stage 1 : Detect input type
    # ----------------------------------------------------------------
    input_type = "image" if _is_image_path(input_value) else "text"

    print()
    print(f"Input Type   : {input_type.upper()}")
    print(f"Input Value  : {input_value[:80]}{'...' if len(input_value) > 80 else ''}")
    print()

    # ----------------------------------------------------------------
    # Stage 2 : Vision Service  (image path only)
    # ----------------------------------------------------------------
    vision_output = None
    vision_time = None
    text_to_analyze = input_value  # default for plain text input

    if input_type == "image":
        print("-" * 50)
        print("Stage 1/3 — Vision Service")
        print("-" * 50)

        t = time.perf_counter()
        vision_output = analyze_image(input_value)
        vision_time = time.perf_counter() - t

        text_to_analyze = _extract_text_from_vision(vision_output)

        if text_to_analyze:
            print(f"✓ OCR text extracted ({len(text_to_analyze)} chars)")
        else:
            print("⚠ No text extracted from image — RoBERTa and Emotion will run on empty string")

        print(f"  Vision time : {vision_time:.2f}s")
        print()

    # ----------------------------------------------------------------
    # Stage 3 : RoBERTa Service
    # ----------------------------------------------------------------
    print("-" * 50)
    stage_label = "Stage 2/3" if input_type == "image" else "Stage 1/2"
    print(f"{stage_label} — RoBERTa Manipulation Detection")
    print("-" * 50)

    t = time.perf_counter()
    roberta_output = predict_manipulation(text_to_analyze)
    roberta_time = time.perf_counter() - t

    print(f"  RoBERTa time : {roberta_time:.2f}s")
    print()

    # ----------------------------------------------------------------
    # Stage 4 : Emotion Service
    # ----------------------------------------------------------------
    print("-" * 50)
    stage_label = "Stage 3/3" if input_type == "image" else "Stage 2/2"
    print(f"{stage_label} — Emotion Analysis")
    print("-" * 50)

    t = time.perf_counter()
    emotion_output = predict_emotion(text_to_analyze)
    emotion_time = time.perf_counter() - t

    print(f"  Emotion time : {emotion_time:.2f}s")
    print()

    # ----------------------------------------------------------------
    # Summary
    # ----------------------------------------------------------------
    total_time = time.perf_counter() - total_start

    print("=" * 50)
    print("                    SUMMARY")
    print("=" * 50)
    print(f"{'Input Type':<20}: {input_type}")
    print(f"{'RoBERTa Label':<20}: {roberta_output['label']}")
    print(f"{'RoBERTa Confidence':<20}: {roberta_output['confidence'] * 100:.2f}%")
    print(f"{'Primary Emotion':<20}: {emotion_output['primary_emotion'].capitalize()}")
    print(f"{'Emotion Confidence':<20}: {emotion_output['confidence'] * 100:.2f}%")
    print()
    print("Timing")
    print("-" * 20)
    if vision_time is not None:
        print(f"{'Vision Service':<20}: {vision_time:.2f}s")
    print(f"{'RoBERTa Service':<20}: {roberta_time:.2f}s")
    print(f"{'Emotion Service':<20}: {emotion_time:.2f}s")
    print(f"{'Total':<20}: {total_time:.2f}s")
    print()
    print("=" * 50)
    print("         ORCHESTRATOR — ANALYSIS COMPLETE")
    print("=" * 50)
    print()

    return {
        "input_type": input_type,
        "original_input": input_value,
        "text_analyzed": text_to_analyze,
        "vision_output": vision_output,
        "roberta_output": roberta_output,
        "emotion_output": emotion_output,
        "timing": {
            "vision_service": vision_time,
            "roberta_service": roberta_time,
            "emotion_service": emotion_time,
            "total": total_time,
        },
    }
