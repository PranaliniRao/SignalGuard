"""
Verdict normalisation shared by the Meta Judge, the report service and the
orchestrator.  Pure functions - no imports from services or other agents.

Every specialist agent answers with a *label* from its own taxonomy.  To compare
agents (agreement, fallback voting, report highlights) the labels are first
normalised to one of:

    "manipulation"  - the label asserts a manipulation finding
    "benign"        - the label asserts nothing manipulative (e.g. "none")
    None            - no usable verdict: the agent failed / is unavailable,
                      returned an unrecognised label, or is purely descriptive
                      (the Relationship agent names the relationship, it does
                      not judge manipulation).
"""

import re
from typing import Any, Dict, List, Optional, Tuple

MANIPULATION = "manipulation"
BENIGN = "benign"
UNCERTAIN = "uncertain"
INCONCLUSIVE = "inconclusive"

V2_ALLOWED_VERDICTS = frozenset({MANIPULATION, BENIGN, UNCERTAIN})

# Agents whose labels describe the situation rather than judge manipulation.
DESCRIPTIVE_AGENTS = frozenset({"relationship"})

# Fewer valid agent verdicts than this => agreement / fallback voting is unreliable.
MIN_VALID_AGENT_VERDICTS = 3


def _norm(label: Any) -> str:
    """Lower-case, treat '_' and '-' as spaces, collapse whitespace, trim punctuation."""
    text = re.sub(r"[\s_\-]+", " ", str(label if label is not None else "").strip().lower())
    return text.strip(" .\"'")


# Labels that mean "no usable verdict" (failure / unknown / undecided).
_UNAVAILABLE = {_norm(x) for x in (
    "", "error", "unknown", "unavailable", "not available", "n/a", "na", "failed",
    "inconclusive", "unclear", "uncertain", "undetermined",
)}

# Labels that assert nothing manipulative.
BENIGN_LABELS = {_norm(x) for x in (
    "none", "no_manipulation", "non_manipulative", "not_manipulative", "no manipulation",
    "benign", "neutral", "clean", "no",
    # Context-agent labels that explain content as ordinary communication
    "sarcasm", "humour", "humor", "romantic conversation", "parent-child conversation",
    "support message", "genuine concern", "formal / standard communication",
)}

# Labels that assert a manipulation finding.
MANIPULATION_LABELS = {_norm(x) for x in (
    "persuasion", "dependency creation", "emotional coercion", "fear induction",
    "financial manipulation", "social isolation",                      # intent
    "loneliness", "fear", "insecurity", "low self esteem",
    "need for approval", "fomo", "grief", "guilt",                     # vulnerability
    "anger", "shame", "hope", "empathy", "pride",                      # emotion exploitation
    "guilt tripping", "gaslighting", "authority bias", "scarcity",
    "reciprocity", "social proof", "emotional blackmail", "urgency tactics",  # strategy
    "suspicious / adversarial",                                        # context
    "money", "control", "attention", "dependency",
    "information", "obedience",                                        # motive
    "confirmation bias", "scarcity bias",
    "reciprocity bias", "bandwagon effect",                            # bias
    "manipulation", "manipulative",                                    # judge / RoBERTa
)}


def normalize_verdict(label: Any, agent_key: Optional[str] = None) -> Optional[str]:
    """Return "manipulation", "benign" or None (no usable verdict)."""
    if agent_key in DESCRIPTIVE_AGENTS:
        return None
    text = _norm(label)
    if text in _UNAVAILABLE:
        return None
    if text in BENIGN_LABELS:
        return BENIGN
    if text in MANIPULATION_LABELS:
        return MANIPULATION
    return None


def is_agent_available(result: Any) -> bool:
    """False for an agent that failed (exception, unparsable reply, error label)."""
    if not isinstance(result, dict):
        return False
    if result.get("available") is False or result.get("status") == "error" or "error" in result:
        return False
    return _norm(result.get("label")) != "error"


def normalize_v2_verdict(verdict: Any, agent_key: Optional[str] = None) -> Optional[str]:
    """
    v2 verdict normalisation: vote comes ONLY from the explicit `verdict` field.
    Descriptive agents (relationship) and 'uncertain'/missing/invalid verdicts
    abstain (return None) so they never count as benign or manipulation votes.
    """
    if agent_key in DESCRIPTIVE_AGENTS:
        return None
    if not isinstance(verdict, str):
        return None
    text = verdict.strip().lower()
    if text == MANIPULATION:
        return MANIPULATION
    if text == BENIGN:
        return BENIGN
    return None


def agent_verdict(
    agent_key: str, result: Any, pipeline_version: str = "legacy"
) -> Optional[str]:
    """Normalised verdict for one agent result; None if unavailable / descriptive."""
    if not is_agent_available(result):
        return None
    if pipeline_version == "v2":
        return normalize_v2_verdict(result.get("verdict"), agent_key)
    return normalize_verdict(result.get("label"), agent_key)


def is_manipulation_finding(
    agent_key: str, result: Any, pipeline_version: str = "legacy"
) -> bool:
    """True only for a valid agent output that asserts a manipulation finding."""
    return agent_verdict(agent_key, result, pipeline_version=pipeline_version) == MANIPULATION


# ---------------------------------------------------------------------------
# Deterministic evidence verification & span-overlap grouping (v2)
# ---------------------------------------------------------------------------

_QUOTE_TRANSLATION = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',
})


def normalize_evidence_text(text: Any) -> str:
    """Normalise case, curly quote marks, and whitespace for substring matching."""
    if text is None:
        return ""
    s = str(text).translate(_QUOTE_TRANSLATION).lower()
    return re.sub(r"\s+", " ", s).strip()


def extract_allowed_source_texts(
    text_analyzed: str, vision_output: Optional[Dict[str, Any]] = None
) -> List[str]:
    """
    Return the list of allowed source strings for evidence verification.
    For text inputs: [text_analyzed].
    For image inputs: text_analyzed plus the Qwen text fields placed in agent context.
    """
    sources: List[str] = []
    if isinstance(text_analyzed, str) and text_analyzed.strip():
        sources.append(text_analyzed)

    if isinstance(vision_output, dict) and vision_output:
        for k in ("ocr_text", "text", "extracted_text", "description", "scene_description"):
            v = vision_output.get(k)
            if isinstance(v, str) and v.strip():
                sources.append(v)

        for nested_key in ("visual_facts", "psychological_observations"):
            nested = vision_output.get(nested_key)
            if isinstance(nested, dict):
                for v in nested.values():
                    if isinstance(v, str) and v.strip():
                        sources.append(v)
                    elif isinstance(v, list):
                        joined = ", ".join(str(x).strip() for x in v if str(x).strip())
                        if joined:
                            sources.append(joined)
    return sources


def verify_quote(quote: Any, normalized_sources: List[str]) -> bool:
    """True iff `quote` is non-empty after normalisation and is a substring of a source."""
    nq = normalize_evidence_text(quote)
    if not nq:
        return False
    return any(nq in src for src in normalized_sources)


def verify_agent_evidence(
    agent_result: Dict[str, Any],
    source_texts: List[str],
    agent_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Deterministically verify an agent's evidence quotes against `source_texts`.
    Mutates and returns `agent_result` with:
      - `verified_evidence`: list of quotes that matched `source_texts`
      - `evidence_verified`: bool
      - downgrades `verdict` from 'manipulation' to 'uncertain' if no quote verifies.
    """
    if not is_agent_available(agent_result):
        agent_result["evidence_verified"] = False
        agent_result["verified_evidence"] = []
        return agent_result

    norm_sources = [normalize_evidence_text(s) for s in source_texts if normalize_evidence_text(s)]
    combined = " ".join(norm_sources)
    if combined and combined not in norm_sources:
        norm_sources.append(combined)

    raw_evidence = agent_result.get("evidence") or []
    if isinstance(raw_evidence, str):
        raw_evidence = [raw_evidence]
    elif not isinstance(raw_evidence, list):
        raw_evidence = []

    verified = [str(q) for q in raw_evidence if verify_quote(q, norm_sources)]
    verdict = agent_result.get("verdict")
    if isinstance(verdict, str):
        verdict = verdict.strip().lower()

    if agent_key in DESCRIPTIVE_AGENTS:
        agent_result["verified_evidence"] = verified
        agent_result["evidence_verified"] = (len(verified) == len(raw_evidence)) if raw_evidence else True
        return agent_result

    if verdict == MANIPULATION:
        if not verified:
            agent_result["verdict"] = UNCERTAIN
            agent_result["evidence_verified"] = False
            agent_result["verified_evidence"] = []
        else:
            agent_result["verified_evidence"] = verified
            agent_result["evidence_verified"] = (len(verified) == len(raw_evidence))
    else:
        agent_result["verified_evidence"] = verified
        agent_result["evidence_verified"] = (len(verified) == len(raw_evidence)) if raw_evidence else True

    return agent_result


def group_verified_evidence(
    agents: Dict[str, Any], primary_text: str
) -> Dict[str, Any]:
    """
    Group verified quotes from manipulation-verdict agents by character-span overlap
    in `primary_text` so N agents citing the same phrase count as ONE group.
    """
    norm_primary = normalize_evidence_text(primary_text)
    span_items: List[Tuple[int, int, str, str]] = []
    non_primary_items: Dict[str, set] = {}
    non_primary_quotes: Dict[str, List[str]] = {}

    for agent_key, res in (agents or {}).items():
        if agent_key in DESCRIPTIVE_AGENTS or not is_agent_available(res):
            continue
        if res.get("verdict") != MANIPULATION or not res.get("evidence_verified"):
            continue
        quotes = res.get("verified_evidence")
        if quotes is None:
            quotes = res.get("evidence") or []
        for q in quotes:
            nq = normalize_evidence_text(q)
            if not nq:
                continue
            idx = norm_primary.find(nq) if norm_primary else -1
            if idx >= 0:
                span_items.append((idx, idx + len(nq), agent_key, str(q)))
            else:
                non_primary_items.setdefault(nq, set()).add(agent_key)
                non_primary_quotes.setdefault(nq, []).append(str(q))

    # Merge overlapping spans in primary text
    span_items.sort(key=lambda x: (x[0], x[1]))
    groups: List[Dict[str, Any]] = []
    for start, end, agent_key, quote in span_items:
        if groups and start < groups[-1]["end"] and groups[-1]["start"] < end:
            g = groups[-1]
            g["end"] = max(g["end"], end)
            g["agents"].add(agent_key)
            if quote not in g["quotes"]:
                g["quotes"].append(quote)
        else:
            groups.append({
                "start": start,
                "end": end,
                "agents": {agent_key},
                "quotes": [quote],
            })

    formatted: List[Dict[str, Any]] = []
    for idx_g, g in enumerate(groups, 1):
        agents_list = sorted(g["agents"])
        formatted.append({
            "group_id": idx_g,
            "span": [g["start"], g["end"]],
            "quotes": g["quotes"],
            "agents": agents_list,
            "agent_count": len(agents_list),
        })

    for nq, agent_set in non_primary_items.items():
        agents_list = sorted(agent_set)
        formatted.append({
            "group_id": len(formatted) + 1,
            "span": None,
            "quotes": list(dict.fromkeys(non_primary_quotes[nq])),
            "agents": agents_list,
            "agent_count": len(agents_list),
        })

    return {
        "independent_evidence_groups": len(formatted),
        "agents_per_group": [g["agent_count"] for g in formatted],
        "groups": formatted,
    }


def build_compact_summary(analysis: Dict[str, Any], include_judge: bool = False) -> Dict[str, Any]:
    """
    Build a compact structured summary for v2 Judge / Meta-Judge prompts.
    Drops long free-text agent reasoning to reduce token usage and prevent
    prompt bloat. Labels emotion distribution as context only, not evidence.
    """
    roberta = analysis.get("roberta_output") or {}
    emotion = analysis.get("emotion_output") or {}
    agents = analysis.get("agents") or {}

    compact_agents: Dict[str, Any] = {}
    for k, res in agents.items():
        if not isinstance(res, dict):
            continue
        if not is_agent_available(res):
            compact_agents[k] = {"available": False, "verdict": None}
            continue
        compact_agents[k] = {
            "verdict": res.get("verdict"),
            "label": res.get("label"),
            "verified_quotes": res.get("verified_evidence", res.get("evidence", [])),
            "evidence_verified": bool(res.get("evidence_verified", False)),
            "benign_reading": res.get("benign_reading", ""),
        }

    summary: Dict[str, Any] = {
        "input_type": analysis.get("input_type", "text"),
        "text_analyzed": analysis.get("text_analyzed", ""),
        "roberta": {
            "label": roberta.get("label"),
            "p_manipulative": analysis.get("p_manipulative"),
            "probabilities": roberta.get("probabilities"),
        },
        "emotion_context_only_not_evidence": {
            "primary_emotion": emotion.get("primary_emotion"),
            "all_emotions": emotion.get("all_emotions"),
        },
        "evidence_groups": analysis.get("evidence_groups"),
        "agents": compact_agents,
    }

    if analysis.get("vision_output"):
        vo = analysis["vision_output"]
        summary["vision_context"] = {
            "ocr_text": vo.get("ocr_text") or vo.get("extracted_text"),
            "visual_facts": vo.get("visual_facts"),
            "psychological_observations": vo.get("psychological_observations"),
        }

    if include_judge:
        judge = analysis.get("judge") or {}
        summary["judge"] = {
            "decision": judge.get("decision"),
            "confidence": judge.get("confidence"),
            "status": judge.get("status"),
            "supporting_evidence": judge.get("supporting_evidence", judge.get("evidence", [])),
            "opposing_evidence": judge.get("opposing_evidence", []),
            "strongest_benign_reading": judge.get("strongest_benign_reading", ""),
            "disagrees_with_roberta": judge.get("disagrees_with_roberta"),
            "reasoning": judge.get("reasoning", ""),
        }

    return summary


# ---------------------------------------------------------------------------
# Analysis integrity (warnings shared by console report, JSON export and UI)
# ---------------------------------------------------------------------------

def _pretty(key: str) -> str:
    return str(key).replace("_", " ")


def build_integrity(analysis: Dict[str, Any]) -> Dict[str, Any]:
    """
    Summarise how trustworthy the analysis is.

    status: "complete"     - nothing failed
            "partial"      - some agents unavailable, final decision still verified
            "degraded"     - Meta Judge unavailable, fallback decision (unverified)
            "inconclusive" - no final decision could be made
    """
    agents = analysis.get("agents") or {}
    judge = analysis.get("judge") or {}
    meta = analysis.get("meta_judge") or {}
    gate = analysis.get("gate") or {}
    pipeline_version = analysis.get("pipeline_version", "legacy")
    if not isinstance(agents, dict):
        agents = {}

    unavailable = [k for k, v in agents.items() if not is_agent_available(v)]
    valid_agents = sum(
        1 for k, v in agents.items() if agent_verdict(k, v, pipeline_version=pipeline_version) is not None
    )

    warnings: List[str] = []
    if unavailable:
        names = ", ".join(_pretty(k) for k in unavailable)
        warnings.append(
            f"{len(unavailable)} of {len(agents)} specialist agents were unavailable ({names}). "
            "Their analysis is not included in the findings."
        )
    if judge.get("status") == "error":
        warnings.append("The Judge could not complete its analysis.")

    meta_status = gate.get("status") if gate.get("status") in ("degraded", "error") else meta.get("status")
    final = gate.get("final_decision") or meta.get("final_decision", judge.get("decision"))
    if meta_status == "degraded":
        warnings.append(
            "The final decision is unverified: the Meta Judge was unavailable and a fallback was used."
        )
    elif meta_status == "error" or final == INCONCLUSIVE:
        warnings.append("No reliable final decision could be made (inconclusive).")
    if meta.get("fallback") == "tie":
        warnings.append("The fallback vote was an exact tie between manipulation and benign signals.")
    if meta.get("agreement_insufficient"):
        warnings.append("Too few valid agent verdicts to compute a reliable agreement score.")

    if meta_status == "error" or final == INCONCLUSIVE:
        status = INCONCLUSIVE
    elif meta_status == "degraded":
        status = "degraded"
    elif warnings:
        status = "partial"
    else:
        status = "complete"

    requires_review = bool(
        gate.get("requires_human_review")
        or meta.get("requires_human_review")
        or status in (INCONCLUSIVE, "degraded")
        or meta.get("agreement_insufficient")
    )
    return {
        "status": status,
        "warnings": warnings,
        "requires_human_review": requires_review,
        "unavailable_agents": unavailable,
        "valid_agent_verdicts": valid_agents,
    }
