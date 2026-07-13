"""
Orchestrator — Digital Manipulation Detector.

Coordinates the Vision, RoBERTa, Emotion services, and all 8
specialized psychological agents.

Accepts either a raw text string or an image file path, routes
input through the appropriate services and agents, and returns
a single unified analysis dictionary.

NOT YET IMPLEMENTED:
    - Judge Agent
    - Meta Judge Agent
    - Report generation
"""

import os
import time
import types

import requests

from services.vision_service import analyze_image
from services.roberta_service import predict_manipulation
from services.emotion_service import predict_emotion

from agents.intent import IntentAgent
from agents.vulnerability import VulnerabilityAgent
from agents.emotion_exploitation import EmotionExploitationAgent
from agents.strategy import StrategyAgent
from agents.context import ContextAgent
from agents.motive import MotiveAgent
from agents.bias import BiasAgent
from agents.relationship import RelationshipAgent

# ---------------------------------------------------------------------------
# Qwen text endpoint
# Update QWEN_BASE_URL whenever you restart the Colab runtime.
# ---------------------------------------------------------------------------

QWEN_BASE_URL = "https://doorbell-veto-neurotic.ngrok-free.dev"
QWEN_TEXT_URL = f"{QWEN_BASE_URL}/generate"

# ---------------------------------------------------------------------------
# Agent registry — order defines execution sequence
# (remaining 7 agents pending /generate endpoint verification)
# ---------------------------------------------------------------------------

_AGENTS = [
    ("vulnerability",        VulnerabilityAgent()),
    ("emotion_exploitation", EmotionExploitationAgent()),
    ("strategy",             StrategyAgent()),
    ("context",              ContextAgent()),
    ("motive",               MotiveAgent()),
    ("bias",                 BiasAgent()),
    ("relationship",         RelationshipAgent()),
]

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".gif"}


def _is_image_path(input_value: str) -> bool:
    """Return True if the input string looks like a path to a supported image file."""
    _, ext = os.path.splitext(input_value)
    return ext.lower() in _IMAGE_EXTENSIONS


def _extract_text_from_vision(vision_result: dict) -> str:
    """
    Pull the OCR / descriptive text out of the Vision Service response.

    Checks top-level keys first, then digs into nested dicts (e.g.
    visual_facts.ocr_text, visual_facts.scene_description).
    Returns an empty string if no text is found.
    """
    _TEXT_KEYS = ("ocr_text", "text", "extracted_text", "description", "scene_description", "content", "result")

    # Top-level check
    for key in _TEXT_KEYS:
        value = vision_result.get(key)
        if value and isinstance(value, str) and value.strip():
            return value.strip()

    # One level deep — handles Qwen's visual_facts nested structure
    for nested in vision_result.values():
        if isinstance(nested, dict):
            # Prefer ocr_text if present and non-empty, else fall back to scene_description
            for key in _TEXT_KEYS:
                value = nested.get(key)
                if value and isinstance(value, str) and value.strip():
                    return value.strip()

    return ""


def _call_qwen_text(prompt: str) -> str:
    """
    Send a text prompt to the Qwen LLM endpoint and return the raw response string.

    Used to wire call_llm() on each agent instance without modifying agent code.
    """
    response = requests.post(
        QWEN_TEXT_URL,
        json={"prompt": prompt},
        headers={"ngrok-skip-browser-warning": "true"},
        timeout=120,
    )
    response.raise_for_status()
    data = response.json()

    # Accept common response key names from the Qwen API
    for key in ("response", "text", "output", "result", "generated_text", "content"):
        if key in data and isinstance(data[key], str):
            return data[key]

    # Fallback: return the entire JSON as a string so parse_response can attempt recovery
    return str(data)


def _build_intent_prompt(analysis: dict) -> str:
    """
    Build a rich, context-aware prompt for the Intent Agent by combining
    the original text with RoBERTa, Emotion, and Vision outputs.
    """
    agent = IntentAgent()
    text = analysis["text_analyzed"]

    # Enrich the base user prompt with service context
    roberta = analysis["roberta_output"]
    emotion = analysis["emotion_output"]
    vision  = analysis["vision_output"]

    context_block = f"""Additional Context from AI Services:
- RoBERTa Manipulation Score : {roberta['label']} (confidence: {roberta['confidence'] * 100:.1f}%)
- Primary Emotion Detected   : {emotion['primary_emotion']} (confidence: {emotion['confidence'] * 100:.1f}%)
- All Emotions               : {', '.join(f"{k}: {v*100:.1f}%" for k, v in emotion['all_emotions'].items())}"""

    if vision:
        vf = vision.get("visual_facts", {})
        po = vision.get("psychological_observations", {})
        context_block += f"""
- Scene Description          : {vf.get('scene_description', 'N/A')}
- Emotional Tone (Visual)    : {', '.join(po.get('emotional_tone', []))}
- Urgency Cues               : {', '.join(po.get('urgency_cues', [])) or 'none'}
- Fear Cues                  : {', '.join(po.get('fear_cues', [])) or 'none'}"""

    labels_str = ", ".join(agent.get_labels())
    user_prompt = f"""Analyze the following text to determine the underlying intent:
---
{text}
---
{context_block}
---
Select one label from: {labels_str}.
"""
    return f"System Instruction:\n{agent.system_prompt_template}\n\nUser Input:\n{user_prompt}"


def _run_intent_agent(analysis: dict) -> dict:
    """
    Run the Intent Agent using the full analysis context.
    Builds an enriched prompt, calls Qwen /generate, parses the response.
    Returns a standardised result dict — never raises.
    """
    agent = IntentAgent()

    print()
    print("=" * 50)
    print("           INTENT AGENT — ANALYSIS")
    print("=" * 50)
    print()

    t = time.perf_counter()
    print("Intent Agent...")

    try:
        prompt = _build_intent_prompt(analysis)
        raw_response = _call_qwen_text(prompt)
        result = agent.parse_response(raw_response)
        elapsed = time.perf_counter() - t
        print(f"\u2713 Complete ({elapsed:.3f}s)")
        print(f"  Label      : {result.get('label')}")
        print(f"  Confidence : {result.get('confidence', 0.0) * 100:.1f}%")
    except Exception as e:
        elapsed = time.perf_counter() - t
        print(f"\u2717 Failed  ({elapsed:.3f}s) \u2014 {e}")
        result = {
            "agent_name": agent.agent_name,
            "error": str(e),
            "label": "error",
            "confidence": 0.0,
            "reasoning": f"Agent raised an exception: {e}",
            "evidence": [],
            "risk_contribution": 0.0,
        }

    print()
    print("=" * 50)
    return result


def _run_agents(text: str) -> tuple[dict, float]:
    """
    Run remaining specialized agents sequentially against the given text.

    Returns:
        A tuple of (agents_dict, total_agent_time).
        Each agent result is stored under its key name.
        If an agent raises an exception its slot contains an error dict.
    """
    print()
    print("=" * 50)
    print("           REMAINING AGENTS — ANALYSIS")
    print("=" * 50)
    print()

    agents_start = time.perf_counter()
    results = {}

    for key, agent in _AGENTS:
        agent_label = agent.agent_name
        print(f"{agent_label}...")

        # Wire Qwen into this agent instance without touching the agent class
        agent.call_llm = types.MethodType(
            lambda self, prompt: _call_qwen_text(prompt), agent
        )

        t = time.perf_counter()
        try:
            results[key] = agent.analyze(text)
            elapsed = time.perf_counter() - t
            print(f"\u2713 Complete ({elapsed:.3f}s)")
        except Exception as e:
            elapsed = time.perf_counter() - t
            print(f"\u2717 Failed  ({elapsed:.3f}s) \u2014 {e}")
            results[key] = {
                "agent_name": agent_label,
                "error": str(e),
                "label": "error",
                "confidence": 0.0,
                "reasoning": f"Agent raised an exception: {e}",
                "evidence": [],
                "risk_contribution": 0.0,
            }
        print()

    total_agent_time = time.perf_counter() - agents_start
    print(f"{'Total Agent Time':<20}: {total_agent_time:.2f}s")
    print()

    return results, total_agent_time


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
        A unified analysis dictionary containing service outputs,
        all agent results, and full timing breakdown.
    """
    total_start = time.perf_counter()

    print()
    print("=" * 50)
    print("           ORCHESTRATOR \u2014 ANALYSIS START")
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
    text_to_analyze = input_value

    if input_type == "image":
        print("-" * 50)
        print("Stage 1/3 \u2014 Vision Service")
        print("-" * 50)

        t = time.perf_counter()
        vision_output = analyze_image(input_value)
        vision_time = time.perf_counter() - t

        text_to_analyze = _extract_text_from_vision(vision_output)

        if text_to_analyze:
            print(f"\u2713 OCR text extracted ({len(text_to_analyze)} chars)")
        else:
            print("\u26a0 No text extracted from image \u2014 downstream services will run on empty string")

        print(f"  Vision time : {vision_time:.2f}s")
        print()

    # ----------------------------------------------------------------
    # Stage 3 : RoBERTa Service
    # ----------------------------------------------------------------
    print("-" * 50)
    stage_label = "Stage 2/3" if input_type == "image" else "Stage 1/3"
    print(f"{stage_label} \u2014 RoBERTa Manipulation Detection")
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
    stage_label = "Stage 3/3" if input_type == "image" else "Stage 2/3"
    print(f"{stage_label} \u2014 Emotion Analysis")
    print("-" * 50)

    t = time.perf_counter()
    emotion_output = predict_emotion(text_to_analyze)
    emotion_time = time.perf_counter() - t

    print(f"  Emotion time : {emotion_time:.2f}s")
    print()

    # ----------------------------------------------------------------
    # Stage 5 : Specialized Agents
    # ----------------------------------------------------------------
    print("-" * 50)
    stage_label = "Stage 3/3" if input_type == "image" else "Stage 3/3"
    print(f"{stage_label} \u2014 Specialized Agents")
    print("-" * 50)

    # ----------------------------------------------------------------
    # Stage 5 : Intent Agent (context-aware, verified first)
    # ----------------------------------------------------------------
    partial_analysis = {
        "text_analyzed": text_to_analyze,
        "roberta_output": roberta_output,
        "emotion_output": emotion_output,
        "vision_output":  vision_output,
    }
    intent_result = _run_intent_agent(partial_analysis)

    # ----------------------------------------------------------------
    # Stage 6 : Remaining 7 agents
    # ----------------------------------------------------------------
    agents_results, agents_time = _run_agents(text_to_analyze)
    agents_results["intent"] = intent_result

    # ----------------------------------------------------------------
    # Summary
    # ----------------------------------------------------------------
    total_time = time.perf_counter() - total_start

    print("=" * 50)
    print("                    SUMMARY")
    print("=" * 50)
    print(f"{'Input Type':<22}: {input_type}")
    print(f"{'RoBERTa Label':<22}: {roberta_output['label']}")
    print(f"{'RoBERTa Confidence':<22}: {roberta_output['confidence'] * 100:.2f}%")
    print(f"{'Primary Emotion':<22}: {emotion_output['primary_emotion'].capitalize()}")
    print(f"{'Emotion Confidence':<22}: {emotion_output['confidence'] * 100:.2f}%")
    print()

    # Agent summary
    all_agent_keys = ["intent"] + [k for k, _ in _AGENTS]
    print("Agents")
    print("-" * 22)
    for key in all_agent_keys:
        result = agents_results.get(key, {})
        if "error" in result:
            print(f"  {key:<22}: ERROR")
        else:
            print(f"  {key:<22}: {result.get('label', 'N/A')} ({result.get('confidence', 0.0) * 100:.1f}%)")
    print()

    print("Timing")
    print("-" * 22)
    if vision_time is not None:
        print(f"{'Vision Service':<22}: {vision_time:.2f}s")
    print(f"{'RoBERTa Service':<22}: {roberta_time:.2f}s")
    print(f"{'Emotion Service':<22}: {emotion_time:.2f}s")
    print(f"{'Agents Total':<22}: {agents_time:.2f}s")
    print(f"{'Total':<22}: {total_time:.2f}s")
    print()
    print("=" * 50)
    print("         ORCHESTRATOR \u2014 ANALYSIS COMPLETE")
    print("=" * 50)
    print()

    return {
        "input_type": input_type,
        "original_input": input_value,
        "text_analyzed": text_to_analyze,
        "vision_output": vision_output,
        "roberta_output": roberta_output,
        "emotion_output": emotion_output,
        "agents": agents_results,
        "timing": {
            "vision_service": vision_time,
            "roberta_service": roberta_time,
            "emotion_service": emotion_time,
            "agents_total": agents_time,
            "total": total_time,
        },
    }
