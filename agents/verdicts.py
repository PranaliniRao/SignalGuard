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
from typing import Any, Dict, List, Optional

MANIPULATION = "manipulation"
BENIGN = "benign"
INCONCLUSIVE = "inconclusive"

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


def agent_verdict(agent_key: str, result: Any) -> Optional[str]:
    """Normalised verdict for one agent result; None if unavailable / descriptive."""
    if not is_agent_available(result):
        return None
    return normalize_verdict(result.get("label"), agent_key)


def is_manipulation_finding(agent_key: str, result: Any) -> bool:
    """True only for a valid agent output that asserts a manipulation finding."""
    return agent_verdict(agent_key, result) == MANIPULATION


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
    if not isinstance(agents, dict):
        agents = {}

    unavailable = [k for k, v in agents.items() if not is_agent_available(v)]
    valid_agents = sum(1 for k, v in agents.items() if agent_verdict(k, v) is not None)

    warnings: List[str] = []
    if unavailable:
        names = ", ".join(_pretty(k) for k in unavailable)
        warnings.append(
            f"{len(unavailable)} of {len(agents)} specialist agents were unavailable ({names}). "
            "Their analysis is not included in the findings."
        )
    if judge.get("status") == "error":
        warnings.append("The Judge could not complete its analysis.")

    meta_status = meta.get("status")
    final = meta.get("final_decision", judge.get("decision"))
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
        meta.get("requires_human_review")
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
