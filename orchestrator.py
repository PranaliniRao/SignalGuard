"""
Orchestrator — Digital Manipulation Detector.

Pipeline for TEXT input:
    Text → RoBERTa → Emotion → Agents (read shared context) → Judge → Meta Judge

Pipeline for IMAGE input:
    Image → Vision Service (/analyze-image, called ONCE) → RoBERTa → Emotion
          → Agents (read shared vision_output) → Judge → Meta Judge

Qwen is invoked ONCE via POST /analyze-image (image inputs only).
The full response is stored in analysis["vision_output"] and shared
read-only with every downstream component. No component makes a
second HTTP request to Qwen.

NOT YET IMPLEMENTED:
    - Judge Agent
    - Meta Judge Agent
    - Report generation
"""

import os
import time

from services.vision_service import (
    analyze_image, VisionServiceError, as_dict, format_cue, extra_items,
    KNOWN_VISUAL_FACTS, KNOWN_OBSERVATIONS,
)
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
from agents.judge import JudgeAgent
from agents.metajudge import MetaJudgeAgent
from agents.gate import evaluate_gate, load_gate_params
from agents.prompts_v2 import compute_prompt_hash
from agents.verdicts import (
    agent_verdict,
    build_integrity,
    extract_allowed_source_texts,
    group_verified_evidence,
    verify_agent_evidence,
)
from config import (
    get_pipeline_version,
    skip_agents_outside_band,
    specialists_see_roberta,
)
from services.llm_service import public_error, error_detail, reset_usage_stats, get_usage_stats

# ---------------------------------------------------------------------------
# Qwen Vision endpoint — set QWEN_BASE_URL in .env (see vision_service.py)
# Qwen is called ONCE per image via /analyze-image (vision_service.py).
# No other component calls Qwen directly.
# ---------------------------------------------------------------------------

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

_JUDGE_AGENT = JudgeAgent()
_META_JUDGE_AGENT = MetaJudgeAgent()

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



def _extract_p_manipulative(roberta_output: dict) -> float:
    probs = roberta_output.get("probabilities") or {}
    if isinstance(probs, dict) and "manipulative" in probs:
        return float(probs["manipulative"])
    conf = float(roberta_output.get("confidence", 0.5))
    return conf if roberta_output.get("is_manipulative") else (1.0 - conf)


def _build_agent_context(
    analysis: dict,
    include_roberta: bool = True,
    pipeline_version: str = "legacy",
) -> str:
    """
    Build a structured context string from the shared analysis dictionary.
    This is passed to every agent as their input — no HTTP calls made.
    Combines: original text + (optional RoBERTa) + Emotion + Vision (if image input).
    """
    text    = analysis["text_analyzed"]
    roberta = analysis["roberta_output"]
    emotion = analysis["emotion_output"]
    vision  = analysis.get("vision_output")

    lines = [f"Text: {text}", ""]
    if include_roberta:
        lines.append(f"RoBERTa: {roberta['label']} ({roberta['confidence'] * 100:.1f}% confidence)")
    if pipeline_version == "v2":
        lines.append(
            f"Emotion (context only, not evidence): {emotion['primary_emotion']} "
            f"({emotion['confidence'] * 100:.1f}% confidence)"
        )
        lines.append(
            "All Emotions (context only, not evidence): "
            + ", ".join(f"{k}: {v*100:.1f}%" for k, v in emotion["all_emotions"].items())
        )
    else:
        lines.append(f"Emotion: {emotion['primary_emotion']} ({emotion['confidence'] * 100:.1f}% confidence)")
        lines.append(
            "All Emotions: "
            + ", ".join(f"{k}: {v*100:.1f}%" for k, v in emotion["all_emotions"].items())
        )

    context = "\n".join(lines)

    if vision:
        vf = as_dict(vision.get("visual_facts"))
        po = as_dict(vision.get("psychological_observations"))
        scene = vf.get("scene_description")
        context += f"""

Vision Analysis (Qwen):
  Scene        : {scene if isinstance(scene, str) and scene.strip() else 'N/A'}
  Objects      : {format_cue(vf.get('objects'))}
  Emotional Tone: {format_cue(po.get('emotional_tone'))}
  Urgency Cues : {format_cue(po.get('urgency_cues'))}
  Fear Cues    : {format_cue(po.get('fear_cues'))}
  Persuasion   : {format_cue(po.get('visual_persuasion'))}
  Propaganda   : {format_cue(po.get('propaganda_elements'))}"""
        # Every other cue Qwen returned (authority, scarcity, reward, social proof, ...)
        for label, value in extra_items(po, KNOWN_OBSERVATIONS) + extra_items(vf, KNOWN_VISUAL_FACTS):
            context += f"\n  {label}: {value}"
        if vision.get("confidence") is not None:
            context += f"\n  Vision Confidence: {format_cue(vision.get('confidence'))}"

    return context


def _unavailable_agent(agent_name: str, message: str) -> dict:
    """
    Result for an agent whose analysis could not be obtained. ``message`` must be
    a SAFE public message. The agent is explicitly marked unavailable so reports
    and the UI never treat it as a finding or as evidence.
    """
    return {
        "agent_name": agent_name,
        "available": False,
        "status": "error",
        "error": message,
        "label": "error",
        "verdict": None,
        "confidence": 0.0,
        "reasoning": f"Analysis unavailable: {message}",
        "evidence": [],
        "risk_contribution": 0.0,
    }


def _run_agents(analysis: dict, pipeline_version: str = "legacy") -> tuple[dict, float]:
    """
    Run all 8 specialized agents sequentially with no shared outputs among themselves.
    Note: Because all specialists share the same LLM and input, their agreement is
    NOT independent evidence.
    Each agent reads from the shared analysis dict — no HTTP calls.

    Returns (agents_dict, total_time).
    """
    print()
    print("=" * 50)
    print("              AGENTS \u2014 ANALYSIS")
    print("=" * 50)
    print()

    include_roberta = specialists_see_roberta(pipeline_version)
    context = _build_agent_context(
        analysis, include_roberta=include_roberta, pipeline_version=pipeline_version
    )
    source_texts = extract_allowed_source_texts(
        str(analysis.get("text_analyzed", "")), analysis.get("vision_output")
    )

    agents_start = time.perf_counter()
    results = {}

    for key, agent in _AGENT_REGISTRY:
        print(f"{agent.agent_name}...")
        t = time.perf_counter()
        try:
            result = agent.analyze(context, pipeline_version=pipeline_version)
            elapsed = time.perf_counter() - t
            if result.get("status") == "error":
                # Unparsable model reply: unavailable, not a finding.
                print(f"\u2717 Unavailable ({elapsed:.3f}s) \u2014 {result.get('error')}")
                results[key] = _unavailable_agent(agent.agent_name, result.get("error") or public_error(None))
            else:
                print(f"\u2713 Complete ({elapsed:.3f}s)  label: {result.get('label')}  conf: {result.get('confidence', 0.0)*100:.1f}%")
                result["available"] = True
                if pipeline_version == "v2":
                    verify_agent_evidence(result, source_texts, agent_key=key)
                result["verdict"] = agent_verdict(key, result, pipeline_version=pipeline_version)
                results[key] = result
        except Exception as e:
            elapsed = time.perf_counter() - t
            # Technical detail -> backend log only; the result carries a safe message.
            print(f"\u2717 Failed  ({elapsed:.3f}s) \u2014 {error_detail(e)}")
            results[key] = _unavailable_agent(agent.agent_name, public_error(e))
        print()

    total_agent_time = time.perf_counter() - agents_start
    print(f"{'Total Agent Time':<22}: {total_agent_time:.2f}s")
    print()

    return results, total_agent_time


def _run_judge(analysis: dict, pipeline_version: str = "legacy") -> tuple[dict, float]:
    """Run the Judge using only the completed shared analysis dictionary."""
    print("=" * 50)
    print("              JUDGE — ANALYSIS")
    print("=" * 50)

    started = time.perf_counter()
    try:
        result = _JUDGE_AGENT.analyze(analysis, pipeline_version=pipeline_version)
        elapsed = time.perf_counter() - started
        if result.get("status") == "error":
            print(f"✗ Inconclusive ({elapsed:.3f}s) — {result.get('error')}")
        else:
            print(f"✓ Complete ({elapsed:.3f}s)  decision: {result['decision']}  conf: {result['confidence'] * 100:.1f}%")
    except Exception as e:
        elapsed = time.perf_counter() - started
        print(f"✗ Failed  ({elapsed:.3f}s) — {error_detail(e)}")
        # A failed Judge is "inconclusive", never a clean "no_manipulation".
        # Only the safe public message is stored in the result.
        result = _JUDGE_AGENT.failure_result(public_error(e))

    print()
    return result, elapsed


def _run_meta_judge(analysis: dict, pipeline_version: str = "legacy") -> tuple[dict, float]:
    """Run the Meta Judge using only the completed shared analysis dictionary."""
    print("=" * 50)
    print("           META JUDGE — FINAL DECISION")
    print("=" * 50)

    started = time.perf_counter()
    try:
        result = _META_JUDGE_AGENT.analyze(analysis, pipeline_version=pipeline_version)
        elapsed = time.perf_counter() - started
        if result.get("status") in ("error", "degraded"):
            print(f"✗ {result['status'].capitalize()} ({elapsed:.3f}s)  decision: {result['final_decision']} — {result.get('error')}")
        else:
            print(f"✓ Complete ({elapsed:.3f}s)  decision: {result['final_decision']}  "
                  f"conf: {result['confidence'] * 100:.1f}%  "
                  f"agreement: {result['agreement_score']:.2f}")
    except Exception as e:
        elapsed = time.perf_counter() - started
        print(f"✗ Failed  ({elapsed:.3f}s) — {error_detail(e)}")
        # Never fall back to a clean verdict: genuine positives are kept (degraded),
        # everything else (tie, benign majority, too few verdicts) is "inconclusive".
        # Only the safe public message is stored in the result.
        result = _META_JUDGE_AGENT.failure_result(analysis, public_error(e), pipeline_version=pipeline_version)

    print()
    return result, elapsed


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
    reset_usage_stats()
    pipeline_version = get_pipeline_version()
    prompt_hash = compute_prompt_hash(pipeline_version)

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
    vision_output   = None
    vision_time     = None
    text_to_analyze = input_value

    if input_type == "image":
        print("-" * 50)
        print("Stage 1/3 \u2014 Vision Service (Qwen /analyze-image)")
        print("-" * 50)

        t = time.perf_counter()
        vision_output = analyze_image(input_value)
        vision_time = time.perf_counter() - t

        text_to_analyze = _extract_text_from_vision(vision_output)

        if not text_to_analyze:
            # Never run RoBERTa / Emotion on empty text and report a normal-looking verdict.
            print("\u2717 Qwen response contained no analyzable text")
            raise VisionServiceError(
                502, "Image analysis service returned an invalid response.",
                "no analyzable text in Qwen response",
            )
        print(f"\u2713 Qwen response received, text extracted ({len(text_to_analyze)} chars)")

        print(f"  Vision/Qwen time : {vision_time:.2f}s")
        print()

    # ----------------------------------------------------------------
    # Stage 2 : RoBERTa Service
    # ----------------------------------------------------------------
    print("-" * 50)
    stage = "Stage 2/3" if input_type == "image" else "Stage 1/2"
    print(f"{stage} \u2014 RoBERTa Manipulation Detection")
    print("-" * 50)

    t = time.perf_counter()
    roberta_output = predict_manipulation(text_to_analyze)
    roberta_time = time.perf_counter() - t

    print(f"  RoBERTa time : {roberta_time:.2f}s")
    print()

    # ----------------------------------------------------------------
    # Stage 3 : Emotion Service
    # ----------------------------------------------------------------
    print("-" * 50)
    stage = "Stage 3/3" if input_type == "image" else "Stage 2/2"
    print(f"{stage} \u2014 Emotion Analysis")
    print("-" * 50)

    t = time.perf_counter()
    emotion_output = predict_emotion(text_to_analyze)
    emotion_time = time.perf_counter() - t

    print(f"  Emotion time : {emotion_time:.2f}s")
    print()

    # ----------------------------------------------------------------
    # Stage 4 : Agents — read shared analysis, zero HTTP calls
    # ----------------------------------------------------------------
    p_manipulative = _extract_p_manipulative(roberta_output)

    shared_analysis = {
        "pipeline_version": pipeline_version,
        "prompt_hash":      prompt_hash,
        "input_type":       input_type,
        "text_analyzed":    text_to_analyze,
        "vision_output":    vision_output,   # contains full Qwen response for image inputs
        "roberta_output":   roberta_output,
        "p_manipulative":   p_manipulative,
        "emotion_output":   emotion_output,
    }

    gate_params = load_gate_params() if pipeline_version == "v2" else None
    outside_band = (
        pipeline_version == "v2"
        and skip_agents_outside_band()
        and (p_manipulative <= float(gate_params["lo"]) or p_manipulative >= float(gate_params["hi"]))
    )

    evidence_groups = None
    if outside_band:
        shared_analysis["skipped_agents_outside_band"] = True
        agents_results, agents_time = {}, 0.0
        shared_analysis["agents"] = agents_results
        judge_result = {
            "decision": "manipulation" if roberta_output.get("is_manipulative") else "no_manipulation",
            "confidence": p_manipulative if roberta_output.get("is_manipulative") else (1.0 - p_manipulative),
            "reasoning": "Skipped LLM Judge (SKIP_AGENTS_OUTSIDE_BAND=true; RoBERTa in confident band).",
            "evidence": [],
            "summary": "Skipped (RoBERTa confident band).",
            "status": "skipped",
        }
        judge_time = 0.0
        shared_analysis["judge"] = judge_result
        meta_judge_result = {
            "final_decision": judge_result["decision"],
            "confidence": judge_result["confidence"],
            "agreement_score": 0.0,
            "conflicting_agents": [],
            "evidence": [],
            "reasoning": "Skipped LLM Meta-Judge (SKIP_AGENTS_OUTSIDE_BAND=true; RoBERTa in confident band).",
            "final_summary": "Skipped (RoBERTa confident band).",
            "requires_human_review": False,
            "valid_signals": 1,
            "agreement_insufficient": False,
            "status": "skipped",
        }
        meta_judge_time = 0.0
        shared_analysis["meta_judge"] = meta_judge_result
    else:
        agents_results, agents_time = _run_agents(shared_analysis, pipeline_version=pipeline_version)
        shared_analysis["agents"] = agents_results
        if pipeline_version == "v2":
            evidence_groups = group_verified_evidence(agents_results, text_to_analyze)
            shared_analysis["evidence_groups"] = evidence_groups

        # ----------------------------------------------------------------
        # Stage 5 : Judge — aggregates the completed shared analysis only
        # ----------------------------------------------------------------
        judge_result, judge_time = _run_judge(shared_analysis, pipeline_version=pipeline_version)
        shared_analysis["judge"] = judge_result

        # ----------------------------------------------------------------
        # Stage 6 : Meta Judge — final arbitration / v2 audit
        # ----------------------------------------------------------------
        meta_judge_result, meta_judge_time = _run_meta_judge(shared_analysis, pipeline_version=pipeline_version)
        shared_analysis["meta_judge"] = meta_judge_result

    gate_result = None
    if pipeline_version == "v2":
        gate_result = evaluate_gate(shared_analysis, gate_params=gate_params)
        shared_analysis["gate"] = gate_result
        # Preserve raw Meta-Judge decision/confidence before surfacing gate decision
        meta_judge_result["raw_final_decision"] = meta_judge_result.get("final_decision")
        meta_judge_result["raw_confidence"] = meta_judge_result.get("confidence")
        # Surface gate decision as the authoritative final_decision in meta_judge for
        # downstream consumers (report_service, Flask API, frontend)
        meta_judge_result["final_decision"] = gate_result["final_decision"]
        meta_judge_result["confidence"] = gate_result["confidence"]
        meta_judge_result["confidence_source"] = gate_result["confidence_source"]
        if gate_result["status"] == "degraded":
            meta_judge_result["status"] = "degraded"
            meta_judge_result["requires_human_review"] = True
        elif gate_result["decision_path"] in ("roberta_confident", "roberta_stands", "rescue", "veto"):
            if meta_judge_result.get("status") not in ("error", "degraded", "skipped"):
                meta_judge_result["requires_human_review"] = bool(gate_result["requires_human_review"])

    # Integrity summary (unavailable agents, degraded / inconclusive final decision,
    # human-review flag) - one source of truth for the report, JSON export and UI.
    integrity = build_integrity(shared_analysis)
    usage_stats = get_usage_stats()

    # ----------------------------------------------------------------
    # Summary
    # ----------------------------------------------------------------
    total_time = time.perf_counter() - total_start

    print("=" * 50)
    print("                    SUMMARY")
    print("=" * 50)
    print(f"{'Input Type':<22}: {input_type}")
    print(f"{'Qwen/Vision':<22}: {'1 call via /analyze-image' if input_type == 'image' else 'skipped (text input)'}")
    print(f"{'RoBERTa Label':<22}: {roberta_output['label']}")
    print(f"{'RoBERTa Confidence':<22}: {roberta_output['confidence'] * 100:.2f}%")
    print(f"{'Primary Emotion':<22}: {emotion_output['primary_emotion'].capitalize()}")
    print(f"{'Emotion Confidence':<22}: {emotion_output['confidence'] * 100:.2f}%")
    print()

    print("Judge")
    print("-" * 22)
    print(f"  {'Decision':<20}: {judge_result['decision']}")
    print(f"  {'Confidence':<20}: {judge_result['confidence'] * 100:.1f}%")
    if judge_result.get("status"):
        print(f"  {'Status':<20}: {judge_result['status']}")
    print()

    print("Meta Judge")
    print("-" * 22)
    print(f"  {'Final Decision':<20}: {meta_judge_result['final_decision']}")
    print(f"  {'Confidence':<20}: {meta_judge_result['confidence'] * 100:.1f}%")
    print(f"  {'Agreement Score':<20}: {meta_judge_result['agreement_score']:.2f}")
    print(f"  {'Conflicting Agents':<20}: {meta_judge_result['conflicting_agents']}")
    if meta_judge_result.get("status"):
        print(f"  {'Status':<20}: {meta_judge_result['status']}")
    print(f"  {'Integrity':<20}: {integrity['status']}"
          f"{' (human review required)' if integrity['requires_human_review'] else ''}")
    for warning in integrity["warnings"]:
        print(f"  ⚠ {warning}")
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
        print(f"{'Vision/Qwen':<22}: {vision_time:.2f}s")
    print(f"{'RoBERTa Service':<22}: {roberta_time:.2f}s")
    print(f"{'Emotion Service':<22}: {emotion_time:.2f}s")
    print(f"{'Agents Total':<22}: {agents_time:.2f}s")
    print(f"{'Judge':<22}: {judge_time:.2f}s")
    print(f"{'Meta Judge':<22}: {meta_judge_time:.2f}s")
    print(f"{'Total':<22}: {total_time:.2f}s")
    print()
    print("=" * 50)
    print("         ORCHESTRATOR \u2014 ANALYSIS COMPLETE")
    print("=" * 50)
    print()

    result_payload = {
        "pipeline_version": pipeline_version,
        "prompt_hash":      prompt_hash,
        "input_type":       input_type,
        "original_input":   input_value,
        "text_analyzed":    text_to_analyze,
        "vision_output":    vision_output,
        "roberta_output":   roberta_output,
        "p_manipulative":   p_manipulative,
        "emotion_output":   emotion_output,
        "agents":           agents_results,
        "judge":            judge_result,
        "meta_judge":       meta_judge_result,
        "integrity":        integrity,
        "timing": {
            "vision_service":  vision_time,
            "roberta_service": roberta_time,
            "emotion_service": emotion_time,
            "agents_total":    agents_time,
            "judge":           judge_time,
            "meta_judge":      meta_judge_time,
            "total":           total_time,
        },
        "usage": usage_stats,
    }
    if pipeline_version == "v2":
        result_payload["evidence_groups"] = evidence_groups
        result_payload["gate"] = gate_result
        result_payload["skipped_agents_outside_band"] = outside_band
    return result_payload
