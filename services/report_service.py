"""
Report Service — Explainable Manipulation Report Generator.

Receives the complete shared analysis dictionary produced by the orchestrator.
Performs NO inference. Makes NO API calls. Only formats existing results.

Supported output formats:
  - console  : plain-text (implemented)
  - json     : structured dict  (implemented)
  - html     : HTML string      (placeholder)
  - pdf      : file export      (placeholder — not implemented)
"""

import time
from typing import Any, Dict

from services.vision_service import (
    as_dict, format_cue, extra_items, KNOWN_VISUAL_FACTS, KNOWN_OBSERVATIONS,
)
from agents.verdicts import (
    agent_verdict, build_integrity, is_agent_available, is_manipulation_finding,
)

# ---------------------------------------------------------------------------
# Risk classification
# ---------------------------------------------------------------------------

def _risk_level(final_decision: str, confidence: float, status: str = None) -> str:
    # A failed / unverified analysis has no meaningful risk level.
    if final_decision == "inconclusive" or status in ("error", "degraded"):
        return "Unknown"
    if final_decision != "manipulation":
        if confidence >= 0.80:
            return "Very Low"
        return "Low"
    if confidence >= 0.90:
        return "Very High"
    if confidence >= 0.75:
        return "High"
    if confidence >= 0.50:
        return "Moderate"
    return "Low"


# ---------------------------------------------------------------------------
# Executive summary (pure string formatting — no LLM)
# ---------------------------------------------------------------------------

def _executive_summary(analysis: Dict[str, Any]) -> str:
    meta   = analysis.get("meta_judge", {})
    judge  = analysis.get("judge", {})
    agents = analysis.get("agents", {})
    emotion_out = analysis.get("emotion_output", {})

    decision   = meta.get("final_decision", judge.get("decision", "unknown"))
    confidence = meta.get("confidence", judge.get("confidence", 0.0))
    status     = meta.get("status") if "final_decision" in meta else judge.get("status")
    risk       = _risk_level(decision, confidence, status)
    pipeline_version = analysis.get("pipeline_version", "legacy")

    lines = []

    if decision == "manipulation" and status == "degraded":
        lines.append(
            "This content has been classified as MANIPULATIVE by a fallback "
            "(unverified by the Meta Judge; confidence not available)."
        )
    elif decision == "no_manipulation" and status == "degraded":
        lines.append(
            "This content fell back to RoBERTa NON-MANIPULATIVE due to an incomplete "
            "agent/judge run (unverified, NOT verified clean; human review required)."
        )
    elif decision == "manipulation":
        lines.append(
            f"This content has been classified as MANIPULATIVE with {confidence*100:.1f}% confidence "
            f"(risk level: {risk})."
        )
    elif decision == "no_manipulation":
        lines.append(
            f"This content has been classified as NON-MANIPULATIVE with {confidence*100:.1f}% confidence "
            f"(risk level: {risk})."
        )
    else:
        lines.append(
            "The analysis was INCONCLUSIVE - no reliable decision could be made. "
            "This is NOT a clean result; please retry or review the content manually."
        )

    # Techniques come ONLY from valid agent outputs that assert a manipulation
    # finding. Benign / neutral / "none" / unknown labels, descriptive labels
    # (Relationship) and failed agents are never techniques or evidence.
    manip_agents = [
        (k, v) for k, v in agents.items()
        if is_manipulation_finding(k, v, pipeline_version=pipeline_version)
    ]
    if manip_agents:
        techniques = ", ".join(f"{v['label']} ({k})" for k, v in manip_agents[:4])
        if decision == "manipulation":
            lines.append(f"Primary techniques detected: {techniques}.")
        else:
            lines.append(
                f"Agent signals not upheld by the final decision: {techniques}."
            )

    # Failed agents are reported as unavailable - never as findings.
    unavailable = [k for k, v in agents.items() if not is_agent_available(v)]
    if unavailable:
        lines.append(
            f"Unavailable agent analysis ({len(unavailable)} of {len(agents)}): "
            f"{', '.join(k.replace('_', ' ') for k in unavailable)}. Not included in the findings."
        )

    # Emotional influence
    primary_emotion = emotion_out.get("primary_emotion", "")
    if primary_emotion and primary_emotion.lower() not in ("neutral",):
        lines.append(f"Dominant emotional influence: {primary_emotion.capitalize()}.")

    # Targeted vulnerabilities (valid manipulation findings only)
    vuln = agents.get("vulnerability", {})
    if is_manipulation_finding("vulnerability", vuln, pipeline_version=pipeline_version):
        lines.append(f"Targeted vulnerability: {vuln['label']}.")

    # Key evidence
    evidence = meta.get("reasoning", "") or judge.get("reasoning", "")
    if evidence:
        short = evidence[:300].rstrip()
        if len(evidence) > 300:
            short += "..."
        lines.append(f"Key reasoning: {short}")

    # Conflicting agents note
    conflicting = meta.get("conflicting_agents", [])
    if conflicting:
        resolved = " The Meta Judge resolved these conflicts." if not meta.get("status") else ""
        lines.append(
            f"Note: {len(conflicting)} signal(s) conflicted with the final decision "
            f"({', '.join(conflicting)}).{resolved}"
        )

    integrity = analysis.get("integrity") or build_integrity(analysis)
    if integrity["requires_human_review"]:
        lines.append("Human review required: this analysis is incomplete or unverified.")
    for warning in integrity["warnings"]:
        lines.append(f"Warning: {warning}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Console formatter
# ---------------------------------------------------------------------------

_DIV  = "=" * 52
_LINE = "-" * 52


def _fmt_console(analysis: Dict[str, Any]) -> str:
    parts = []
    a = parts.append

    roberta     = analysis.get("roberta_output", {})
    emotion_out = analysis.get("emotion_output", {})
    vision_out  = analysis.get("vision_output")
    agents      = analysis.get("agents", {})
    judge       = analysis.get("judge", {})
    meta        = analysis.get("meta_judge", {})
    input_type  = analysis.get("input_type", "text")
    text        = analysis.get("text_analyzed", "")

    # ── Header ──────────────────────────────────────────────────────────
    a(_DIV)
    a("   DIGITAL MANIPULATION DETECTOR — REPORT")
    a(_DIV)

    # ── 1. Input Information ─────────────────────────────────────────────
    a("\n1. INPUT INFORMATION")
    a(_LINE)
    a(f"  Input Type    : {input_type.upper()}")
    a(f"  Text Analyzed : {text[:200]}{'...' if len(text) > 200 else ''}")

    # ── Analysis integrity (only shown when something failed / is unverified) ─
    integrity = analysis.get("integrity") or build_integrity(analysis)
    if integrity["warnings"] or integrity["requires_human_review"]:
        a("\n!! ANALYSIS INTEGRITY — " + integrity["status"].upper())
        a(_LINE)
        if integrity["requires_human_review"]:
            a("  Human review required: this analysis is incomplete or unverified.")
        for warning in integrity["warnings"]:
            a(f"  Warning: {warning}")

    # ── 2. Vision Analysis (image only) ──────────────────────────────────
    if input_type == "image" and vision_out:
        a("\n2. VISION ANALYSIS  (Qwen)")
        a(_LINE)
        vf = as_dict(vision_out.get("visual_facts"))
        po = as_dict(vision_out.get("psychological_observations"))
        vc = vision_out.get("confidence", vision_out.get("vision_confidence", "N/A"))
        a(f"  OCR / Scene   : {vf.get('scene_description', 'N/A')}")
        a(f"  Objects       : {format_cue(vf.get('objects'))}")
        a(f"  Emotional Tone: {format_cue(po.get('emotional_tone'))}")
        a(f"  Urgency Cues  : {format_cue(po.get('urgency_cues'))}")
        a(f"  Fear Cues     : {format_cue(po.get('fear_cues'))}")
        a(f"  Persuasion    : {format_cue(po.get('visual_persuasion'))}")
        a(f"  Propaganda    : {format_cue(po.get('propaganda_elements'))}")
        # Every other cue Qwen returned (authority, scarcity, reward, social proof, ...)
        for label, value in extra_items(po, KNOWN_OBSERVATIONS) + extra_items(vf, KNOWN_VISUAL_FACTS):
            a(f"  {label + ' ':<14}: {value}")
        a(f"  Confidence    : {vc}")
    else:
        section_num = 2
        if input_type != "image":
            a("\n2. VISION ANALYSIS")
            a(_LINE)
            a("  N/A — text input")

    # ── 3. RoBERTa Analysis ───────────────────────────────────────────────
    a("\n3. ROBERTA ANALYSIS")
    a(_LINE)
    a(f"  Label         : {roberta.get('label', 'N/A')}")
    a(f"  Confidence    : {roberta.get('confidence', 0.0)*100:.2f}%")
    probs = roberta.get("probabilities") or roberta.get("all_scores") or roberta.get("scores")
    if probs and isinstance(probs, dict):
        a("  Probabilities :")
        for lbl, prob in probs.items():
            a(f"    {lbl:<28}: {prob*100:.2f}%")

    # ── 4. Emotion Analysis ───────────────────────────────────────────────
    a("\n4. EMOTION ANALYSIS")
    a(_LINE)
    a(f"  Primary Emotion : {emotion_out.get('primary_emotion', 'N/A').capitalize()}")
    a(f"  Confidence      : {emotion_out.get('confidence', 0.0)*100:.2f}%")
    all_emotions = emotion_out.get("all_emotions", {})
    if all_emotions:
        a("  All Emotions    :")
        for emo, score in sorted(all_emotions.items(), key=lambda x: -x[1]):
            a(f"    {emo:<28}: {score*100:.2f}%")

    # ── 5. Specialized Agent Results ─────────────────────────────────────
    a("\n5. SPECIALIZED AGENT RESULTS")
    a(_LINE)
    agent_display_names = {
        "intent":               "Intent Agent",
        "vulnerability":        "Vulnerability Agent",
        "emotion_exploitation": "Emotion Exploitation Agent",
        "strategy":             "Strategy Agent",
        "context":              "Context Agent",
        "motive":               "Motive Agent",
        "bias":                 "Bias Agent",
        "relationship":         "Relationship Agent",
    }
    for key, display in agent_display_names.items():
        r = agents.get(key, {})
        a(f"\n  [{display}]")
        if not is_agent_available(r):
            a("    Status    : UNAVAILABLE — analysis could not be completed; excluded from the findings")
            continue
        a(f"    Label     : {r.get('label', 'N/A')}")
        a(f"    Confidence: {r.get('confidence', 0.0)*100:.1f}%")
        reasoning = r.get("reasoning", "")
        if reasoning:
            a(f"    Reasoning : {reasoning[:200]}{'...' if len(reasoning) > 200 else ''}")
        evidence = r.get("evidence", [])
        if evidence:
            a(f"    Evidence  : {'; '.join(str(e) for e in evidence[:3])}")

    # ── 6. Judge Decision ─────────────────────────────────────────────────
    a("\n6. JUDGE DECISION")
    a(_LINE)
    a(f"  Decision      : {judge.get('decision', 'N/A')}")
    if judge.get("status"):
        a(f"  Status        : {judge['status']}")
    a(f"  Confidence    : {judge.get('confidence', 0.0)*100:.1f}%")
    j_reasoning = judge.get("reasoning", "")
    if j_reasoning:
        a(f"  Reasoning     : {j_reasoning[:300]}{'...' if len(j_reasoning) > 300 else ''}")
    j_evidence = judge.get("evidence", [])
    if j_evidence:
        a(f"  Evidence      : {'; '.join(str(e) for e in j_evidence[:3])}")
    if judge.get("summary"):
        a(f"  Summary       : {judge['summary']}")

    # ── 7. Meta Judge ─────────────────────────────────────────────────────
    a("\n7. META JUDGE  (Final Authority)")
    a(_LINE)
    a(f"  Final Decision    : {meta.get('final_decision', 'N/A')}")
    if meta.get("status"):
        a(f"  Status            : {meta['status']}")
    if meta.get("fallback"):
        a(f"  Fallback          : {meta['fallback']}")
    a(f"  Confidence        : {meta.get('confidence', 0.0)*100:.1f}%")
    if meta.get("agreement_insufficient"):
        a("  Agreement Score   : N/A (too few valid agent verdicts)")
    else:
        a(f"  Agreement Score   : {meta.get('agreement_score', 0.0):.2f}")
    conflicting = meta.get("conflicting_agents", [])
    a(f"  Conflicting Agents: {', '.join(conflicting) if conflicting else 'none'}")
    m_reasoning = meta.get("reasoning", "")
    if m_reasoning:
        a(f"  Reasoning         : {m_reasoning[:300]}{'...' if len(m_reasoning) > 300 else ''}")
    if meta.get("final_summary"):
        a(f"  Final Summary     : {meta['final_summary']}")

    # ── 8. Overall Risk Assessment ────────────────────────────────────────
    a("\n8. OVERALL RISK ASSESSMENT")
    a(_LINE)
    risk = _risk_level(meta.get("final_decision", ""), meta.get("confidence", 0.0), meta.get("status"))
    a(f"  Risk Level    : {risk}")

    # ── 9. Executive Summary ──────────────────────────────────────────────
    a("\n9. EXECUTIVE SUMMARY")
    a(_LINE)
    for line in _executive_summary(analysis).split("\n"):
        a(f"  {line}")

    a(f"\n{_DIV}")
    a("              END OF REPORT")
    a(_DIV)

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# JSON formatter
# ---------------------------------------------------------------------------

def _fmt_json(analysis: Dict[str, Any]) -> Dict[str, Any]:
    meta        = analysis.get("meta_judge", {})
    judge       = analysis.get("judge", {})
    roberta     = analysis.get("roberta_output", {})
    emotion_out = analysis.get("emotion_output", {})
    agents      = analysis.get("agents", {})
    vision_out  = analysis.get("vision_output")

    return {
        "input": {
            "type": analysis.get("input_type"),
            "text_analyzed": analysis.get("text_analyzed"),
        },
        "vision": vision_out,
        "roberta": {
            "label":      roberta.get("label"),
            "confidence": roberta.get("confidence"),
        },
        "emotion": {
            "primary_emotion": emotion_out.get("primary_emotion"),
            "confidence":      emotion_out.get("confidence"),
            "all_emotions":    emotion_out.get("all_emotions", {}),
        },
        "agents": {
            k: {
                "label":      v.get("label"),
                "confidence": v.get("confidence"),
                "reasoning":  v.get("reasoning"),
                "evidence":   v.get("evidence", []),
                "available":  is_agent_available(v),
                "verdict":    agent_verdict(k, v, pipeline_version=analysis.get("pipeline_version", "legacy")),
                **({"evidence_verified": v.get("evidence_verified")} if "evidence_verified" in v else {}),
            }
            for k, v in agents.items()
        },
        "judge": {
            "decision":   judge.get("decision"),
            "confidence": judge.get("confidence"),
            "reasoning":  judge.get("reasoning"),
            "evidence":   judge.get("evidence", []),
            "summary":    judge.get("summary"),
            "status":     judge.get("status", "ok"),
            "error":      judge.get("error"),
        },
        "meta_judge": {
            "final_decision":    meta.get("final_decision"),
            "confidence":        meta.get("confidence"),
            "agreement_score":   meta.get("agreement_score"),
            "conflicting_agents": meta.get("conflicting_agents", []),
            "reasoning":         meta.get("reasoning"),
            "final_summary":     meta.get("final_summary"),
            "status":            meta.get("status", "ok"),
            "error":             meta.get("error"),
            "fallback":          meta.get("fallback"),
            "requires_human_review": bool(meta.get("requires_human_review", False)),
            "agreement_insufficient": bool(meta.get("agreement_insufficient", False)),
        },
        "integrity":        analysis.get("integrity") or build_integrity(analysis),
        "risk_level":       _risk_level(meta.get("final_decision", ""), meta.get("confidence", 0.0), meta.get("status")),
        "executive_summary": _executive_summary(analysis),
        **({"pipeline_version": analysis["pipeline_version"]} if "pipeline_version" in analysis else {}),
        **({"prompt_hash": analysis["prompt_hash"]} if "prompt_hash" in analysis else {}),
        **({"gate": analysis["gate"]} if "gate" in analysis else {}),
        **({"evidence_groups": analysis["evidence_groups"]} if "evidence_groups" in analysis else {}),
    }


# ---------------------------------------------------------------------------
# HTML placeholder
# ---------------------------------------------------------------------------

def _fmt_html(analysis: Dict[str, Any]) -> str:
    """HTML export — placeholder for future implementation."""
    raise NotImplementedError("HTML report export is not yet implemented.")


# ---------------------------------------------------------------------------
# PDF placeholder
# ---------------------------------------------------------------------------

def _fmt_pdf(analysis: Dict[str, Any], output_path: str) -> None:
    """PDF export — placeholder for future implementation."""
    raise NotImplementedError("PDF report export is not yet implemented.")


# ---------------------------------------------------------------------------
# Public interface
# ---------------------------------------------------------------------------

def generate_report(analysis: Dict[str, Any], fmt: str = "console") -> Any:
    """
    Generate the Explainable Manipulation Report from the shared analysis dictionary.

    Parameters
    ----------
    analysis : dict
        The complete shared analysis dictionary returned by the orchestrator.
    fmt : str
        Output format. One of: 'console' (default), 'json', 'html', 'pdf'.

    Returns
    -------
    str | dict
        Formatted report string (console/html) or structured dict (json).
        Also stores the console report in analysis['report'].
    """
    print()
    print("=" * 52)
    print("         REPORT GENERATOR")
    print("=" * 52)

    t0 = time.perf_counter()

    print("  Formatting sections...")
    console_report = _fmt_console(analysis)

    print("  Generating executive summary...")
    # Already embedded in _fmt_console; confirm it's present
    analysis["report"] = console_report

    elapsed = time.perf_counter() - t0
    print(f"  Execution Time : {elapsed:.3f}s")
    print("=" * 52)
    print()

    if fmt == "console":
        return console_report
    if fmt == "json":
        return _fmt_json(analysis)
    if fmt == "html":
        return _fmt_html(analysis)
    if fmt == "pdf":
        raise NotImplementedError("PDF report export is not yet implemented.")

    raise ValueError(f"Unknown report format: '{fmt}'. Choose from: console, json, html, pdf.")
