"""
Orchestrator — Digital Manipulation Detector.

Pipeline for TEXT input:
    Text → RoBERTa → Emotion → Agents → Judge → Meta Judge

Pipeline for IMAGE input:
    Image → Vision Service → Qwen (once) → RoBERTa → Emotion → Agents → Judge → Meta Judge

Qwen is called ONCE per image by the orchestrator and stored in
analysis["qwen"]. All agents read from the shared analysis dictionary
— no agent makes an independent HTTP request.

NOT YET IMPLEMENTED:
    - Judge Agent
    - Meta Judge Agent
    - Report generation
"""

import os
import time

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
# Qwen endpoint — update QWEN_BASE_URL on every Colab restart
# ---------------------------------------------------------------------------

QWEN_BASE_URL = "https://doorbell-veto-neurotic.ngrok-free.dev"
QWEN_GENERATE_URL = f"{QWEN_BASE_URL}/generate"

# ---------------------------------------------------------------------------
# Agent registry — order defines execution sequence
# ---------------------------------------------------------------------------

_AGENT_REGISTRY = [
    ("intent",               IntentAgent()),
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
    Pull OCR / descriptive text from the Vision Service response.
    Checks top-level keys first, then one level deep for nested structures
    such as Qwen's visual_facts dict.
    """
    _TEXT_KEYS = ("ocr_text", "text", "extracted_text", "description",
                  "scene_description", "content", "result")

    for key in _TEXT_KEYS:
        value = vision_result.get(key)
        if value and isinstance(value, str) and value.strip():
            return value.strip()

    for nested in vision_result.values():
        if isinstance(nested, dict):
            for key in _TEXT_KEYS:
                value = nested.get(key)
                if value and isinstance(value, str) and value.strip():
                    return value.strip()

    return ""


def _call_qwen_generate(prompt: str) -> str:
    """
    Send a single prompt to POST /generate and return the raw response string.
    Called ONLY by the orchestrator — never by agents directly.
    """
    response = requests.post(
        QWEN_GENERATE_URL,
        json={"prompt": prompt},
        headers={"ngrok-skip-browser-warning": "true"},
        timeout=120,
    )
    response.raise_for_status()
    data = response.json()

    for key in ("response", "text", "output", "result", "generated_text", "content"):
        if key in data and isinstance(data[key], str):
            return data[key]

    return str(data)


def _run_qwen_inference(analysis: dict) -> tuple[dict, float]:
    """
    Build a comprehensive prompt from the full analysis context and call
    Qwen ONCE. Stores the raw response and parsed output in a structured dict.

    Called only for image inputs, after Vision Service has run.
    Returns (qwen_output_dict, elapsed_time).
    """
    print("-" * 50)
    print("Stage 2/4 \u2014 Qwen Inference (single call)")
    print("-" * 50)

    text        = analysis["text_analyzed"]
    vision      = analysis["vision_output"]
    roberta     = analysis["roberta_output"]
    emotion     = analysis["emotion_output"]

    # Build a rich shared prompt covering all psychological dimensions
    vf = vision.get("visual_facts", {}) if vision else {}
    po = vision.get("psychological_observations", {}) if vision else {}

    prompt = f"""You are a psychological manipulation analysis system.
Analyze the following content across ALL dimensions simultaneously.

--- INPUT TEXT ---
{text if text else "(no text extracted from image)"}

--- VISION ANALYSIS ---
Scene Description   : {vf.get('scene_description', 'N/A')}
Objects Detected    : {', '.join(vf.get('objects', [])) or 'none'}
Emotional Tone      : {', '.join(po.get('emotional_tone', [])) or 'none'}
Urgency Cues        : {', '.join(po.get('urgency_cues', [])) or 'none'}
Fear Cues           : {', '.join(po.get('fear_cues', [])) or 'none'}
Reward Cues         : {', '.join(po.get('reward_cues', [])) or 'none'}
Propaganda Elements : {', '.join(po.get('propaganda_elements', [])) or 'none'}
Visual Persuasion   : {', '.join(po.get('visual_persuasion', [])) or 'none'}

--- SERVICE SCORES ---
RoBERTa Label       : {roberta['label']} (confidence: {roberta['confidence'] * 100:.1f}%)
Primary Emotion     : {emotion['primary_emotion']} (confidence: {emotion['confidence'] * 100:.1f}%)
All Emotions        : {', '.join(f"{k}: {v*100:.1f}%" for k, v in emotion['all_emotions'].items())}

--- TASK ---
Provide a comprehensive psychological analysis covering:
1. Manipulation intent and purpose
2. Vulnerabilities being targeted
3. Emotions being exploited
4. Manipulation strategy used
5. Likely motive of the sender
6. Cognitive biases being leveraged
7. Relationship dynamic implied
8. Overall manipulation risk assessment

Respond with a single valid JSON object only.
"""

    t = time.perf_counter()
    print("Calling Qwen...")

    try:
        raw_response = _call_qwen_generate(prompt)
        elapsed = time.perf_counter() - t
        print(f"\u2713 Complete ({elapsed:.2f}s)")
        print()
        return {
            "raw_response": raw_response,
            "success": True,
            "error": None,
        }, elapsed
    except Exception as e:
        elapsed = time.perf_counter() - t
        print(f"\u2717 Failed  ({elapsed:.2f}s) \u2014 {e}")
        print()
        return {
            "raw_response": None,
            "success": False,
            "error": str(e),
        }, elapsed


def _build_agent_prompt(agent, analysis: dict) -> str:
    """
    Build a context-aware prompt for any agent by injecting the shared
    analysis context (RoBERTa, Emotion, Qwen) into the agent's base prompt.
    Agents read from the analysis dict — they never call Qwen themselves.
    """
    text    = analysis["text_analyzed"]
    roberta = analysis["roberta_output"]
    emotion = analysis["emotion_output"]
    qwen    = analysis.get("qwen")

    context_block = f"""Additional Context from AI Services:
- RoBERTa Manipulation Score : {roberta['label']} (confidence: {roberta['confidence'] * 100:.1f}%)
- Primary Emotion Detected   : {emotion['primary_emotion']} (confidence: {emotion['confidence'] * 100:.1f}%)
- All Emotions               : {', '.join(f"{k}: {v*100:.1f}%" for k, v in emotion['all_emotions'].items())}"""

    if qwen and qwen.get("success") and qwen.get("raw_response"):
        context_block += f"""
- Qwen Psychological Analysis: {str(qwen['raw_response'])[:500]}"""

    vision = analysis.get("vision_output")
    if vision:
        vf = vision.get("visual_facts", {})
        po = vision.get("psychological_observations", {})
        context_block += f"""
- Scene Description          : {vf.get('scene_description', 'N/A')}
- Emotional Tone (Visual)    : {', '.join(po.get('emotional_tone', [])) or 'none'}
- Urgency Cues               : {', '.join(po.get('urgency_cues', [])) or 'none'}
- Fear Cues                  : {', '.join(po.get('fear_cues', [])) or 'none'}"""

    labels_str = ", ".join(agent.get_labels())

    # Use the agent's own user prompt template for the core task,
    # then append the shared context block
    user_prompt = agent.user_prompt_template.format(
        text=text,
        labels=labels_str,
    ) + f"\n{context_block}\n"

    return f"System Instruction:\n{agent.system_prompt_template}\n\nUser Input:\n{user_prompt}"


def _run_agents(analysis: dict) -> tuple[dict, float]:
    """
    Run all 8 specialized agents sequentially.
    Each agent receives the full analysis dict as read-only context.
    No agent makes an HTTP request — they read from analysis["qwen"].

    Returns (agents_dict, total_time).
    """
    print()
    print("=" * 50)
    print("              AGENTS \u2014 ANALYSIS")
    print("=" * 50)
    print()

    agents_start = time.perf_counter()
    results = {}

    for key, agent in _AGENT_REGISTRY:
        print(f"{agent.agent_name}...")
        t = time.perf_counter()
        try:
            prompt = _build_agent_prompt(agent, analysis)
            raw_response = _call_qwen_generate(prompt)
            result = agent.parse_response(raw_response)
            elapsed = time.perf_counter() - t
            print(f"\u2713 Complete ({elapsed:.3f}s)  label: {result.get('label')}  conf: {result.get('confidence', 0.0)*100:.1f}%")
            results[key] = result
        except Exception as e:
            elapsed = time.perf_counter() - t
            print(f"\u2717 Failed  ({elapsed:.3f}s) \u2014 {e}")
            results[key] = {
                "agent_name": agent.agent_name,
                "error": str(e),
                "label": "error",
                "confidence": 0.0,
                "reasoning": f"Agent raised an exception: {e}",
                "evidence": [],
                "risk_contribution": 0.0,
            }
        print()

    total_agent_time = time.perf_counter() - agents_start
    print(f"{'Total Agent Time':<22}: {total_agent_time:.2f}s")
    print()

    return results, total_agent_time


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def analyze(input_value: str) -> dict:
    """
    Run the full orchestration pipeline on a text string or image path.

    TEXT  → RoBERTa → Emotion → Agents (read shared context)
    IMAGE → Vision  → Qwen (once) → RoBERTa → Emotion → Agents (read shared context)

    Returns a unified analysis dictionary.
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
    # Stage 2 : Vision Service (image only)
    # ----------------------------------------------------------------
    vision_output = None
    vision_time   = None
    qwen_output   = None
    qwen_time     = None
    text_to_analyze = input_value

    if input_type == "image":
        print("-" * 50)
        print("Stage 1/4 \u2014 Vision Service")
        print("-" * 50)

        t = time.perf_counter()
        vision_output = analyze_image(input_value)
        vision_time = time.perf_counter() - t

        text_to_analyze = _extract_text_from_vision(vision_output)

        if text_to_analyze:
            print(f"\u2713 Text extracted ({len(text_to_analyze)} chars)")
        else:
            print("\u26a0 No text extracted \u2014 downstream services will use empty string")

        print(f"  Vision time : {vision_time:.2f}s")
        print()

        # ------------------------------------------------------------
        # Stage 2 : Qwen — single inference, image inputs only
        # ------------------------------------------------------------
        # Build partial analysis for Qwen prompt (RoBERTa/Emotion not yet run)
        qwen_partial = {
            "text_analyzed": text_to_analyze,
            "vision_output": vision_output,
            "roberta_output": {"label": "pending", "confidence": 0.0, "probabilities": {}},
            "emotion_output": {"primary_emotion": "pending", "confidence": 0.0, "all_emotions": {}},
        }
        qwen_output, qwen_time = _run_qwen_inference(qwen_partial)

    # ----------------------------------------------------------------
    # Stage 3 : RoBERTa Service
    # ----------------------------------------------------------------
    print("-" * 50)
    stage = "Stage 3/4" if input_type == "image" else "Stage 1/3"
    print(f"{stage} \u2014 RoBERTa Manipulation Detection")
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
    stage = "Stage 4/4" if input_type == "image" else "Stage 2/3"
    print(f"{stage} \u2014 Emotion Analysis")
    print("-" * 50)

    t = time.perf_counter()
    emotion_output = predict_emotion(text_to_analyze)
    emotion_time = time.perf_counter() - t

    print(f"  Emotion time : {emotion_time:.2f}s")
    print()

    # ----------------------------------------------------------------
    # Stage 5 : Agents — consume shared analysis, no Qwen calls
    # ----------------------------------------------------------------
    shared_analysis = {
        "input_type":     input_type,
        "text_analyzed":  text_to_analyze,
        "vision_output":  vision_output,
        "qwen":           qwen_output,       # None for text inputs
        "roberta_output": roberta_output,
        "emotion_output": emotion_output,
    }

    agents_results, agents_time = _run_agents(shared_analysis)

    # ----------------------------------------------------------------
    # Summary
    # ----------------------------------------------------------------
    total_time = time.perf_counter() - total_start

    print("=" * 50)
    print("                    SUMMARY")
    print("=" * 50)
    print(f"{'Input Type':<22}: {input_type}")
    print(f"{'Qwen Inference':<22}: {'1 call' if qwen_output else 'skipped (text input)'}")
    print(f"{'RoBERTa Label':<22}: {roberta_output['label']}")
    print(f"{'RoBERTa Confidence':<22}: {roberta_output['confidence'] * 100:.2f}%")
    print(f"{'Primary Emotion':<22}: {emotion_output['primary_emotion'].capitalize()}")
    print(f"{'Emotion Confidence':<22}: {emotion_output['confidence'] * 100:.2f}%")
    print()

    print("Agents")
    print("-" * 22)
    for key, _ in _AGENT_REGISTRY:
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
    if qwen_time is not None:
        print(f"{'Qwen Inference':<22}: {qwen_time:.2f}s")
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
        "input_type":     input_type,
        "original_input": input_value,
        "text_analyzed":  text_to_analyze,
        "vision_output":  vision_output,
        "qwen":           qwen_output,
        "roberta_output": roberta_output,
        "emotion_output": emotion_output,
        "agents":         agents_results,
        "timing": {
            "vision_service":  vision_time,
            "qwen_inference":  qwen_time,
            "roberta_service": roberta_time,
            "emotion_service": emotion_time,
            "agents_total":    agents_time,
            "total":           total_time,
        },
    }
