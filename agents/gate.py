"""
Deterministic Evidence Gate for the v2 SignalGuard pipeline.

Pure function (no LLM, no network, unit-testable). In v2, the gate's output
IS the final decision; the LLM Judge and Meta-Judge supply structured evidence
and audit signals rather than final authority.
"""

import json
import os
from typing import Any, Dict, List, Optional

from agents.verdicts import (
    BENIGN,
    DESCRIPTIVE_AGENTS,
    MANIPULATION,
    MIN_VALID_AGENT_VERDICTS,
    is_agent_available,
    normalize_v2_verdict,
)
from config import DEFAULT_GATE_PARAMS_PATH

DEFAULT_GATE_PARAMS: Dict[str, Any] = {
    "calibrated": False,
    "lo": 0.10,
    "hi": 0.90,
    "n_rescue": 4,
    "g_rescue": 2,
    "m_veto": 4,
    "allow_override": True,
    "validation_sha256": None,
    "calibrated_at": None,
}


def load_gate_params(path: Optional[str] = None) -> Dict[str, Any]:
    """Load gate parameters from JSON, falling back to provisional defaults."""
    target = path or os.getenv("GATE_PARAMS_PATH") or DEFAULT_GATE_PARAMS_PATH
    params = dict(DEFAULT_GATE_PARAMS)
    if target and os.path.exists(target):
        with open(target, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            params.update(loaded)
    return params


def _extract_p_manipulative(roberta_output: Dict[str, Any]) -> float:
    probs = roberta_output.get("probabilities") or {}
    if isinstance(probs, dict) and "manipulative" in probs:
        return float(probs["manipulative"])
    conf = float(roberta_output.get("confidence", 0.5))
    return conf if roberta_output.get("is_manipulative") else (1.0 - conf)


def _roberta_decision(roberta_output: Dict[str, Any], p_manipulative: float) -> str:
    if isinstance(roberta_output.get("is_manipulative"), bool):
        return "manipulation" if roberta_output["is_manipulative"] else "no_manipulation"
    return "manipulation" if p_manipulative >= 0.5 else "no_manipulation"


def _roberta_confidence(decision: str, p_manipulative: float) -> float:
    return round(p_manipulative if decision == "manipulation" else (1.0 - p_manipulative), 6)


def _meta_audit_rejected(meta_judge: Dict[str, Any]) -> bool:
    if not isinstance(meta_judge, dict):
        return True
    if meta_judge.get("status") in ("error", "degraded"):
        return True
    if meta_judge.get("audit_passed") is False:
        return True
    return False


def evaluate_gate(
    analysis: Dict[str, Any],
    gate_params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Apply the deterministic evidence gate to a completed v2 shared analysis.

    Returns a dict with:
      - final_decision: 'manipulation' | 'no_manipulation'
      - confidence: float derived from RoBERTa probability when RoBERTa stands
      - confidence_source: 'roberta_probability' | 'roberta_probability_override'
      - decision_path: 'roberta_confident' | 'roberta_stands' | 'rescue' | 'veto'
      - roberta_overridden: bool
      - override_reason: str | None
      - gate_params: dict
      - uncalibrated: bool
      - condition_counts: dict
      - status: 'ok' | 'degraded'
      - requires_human_review: bool
    """
    params = dict(DEFAULT_GATE_PARAMS)
    if gate_params:
        params.update(gate_params)

    lo = float(params["lo"])
    hi = float(params["hi"])
    n_rescue = int(params["n_rescue"])
    g_rescue = int(params["g_rescue"])
    m_veto = int(params["m_veto"])
    allow_override = bool(params.get("allow_override", True))
    uncalibrated = not bool(params.get("calibrated", False))

    roberta = analysis.get("roberta_output") or {}
    p_manip = analysis.get("p_manipulative")
    if p_manip is None:
        p_manip = _extract_p_manipulative(roberta)
    else:
        p_manip = float(p_manip)

    roberta_label = _roberta_decision(roberta, p_manip)
    roberta_conf = _roberta_confidence(roberta_label, p_manip)

    agents = analysis.get("agents") or {}
    judge = analysis.get("judge") or {}
    meta = analysis.get("meta_judge") or {}
    evidence_groups = analysis.get("evidence_groups") or {}

    available_non_desc = sum(
        1 for k, v in agents.items()
        if k not in DESCRIPTIVE_AGENTS and is_agent_available(v)
    )
    verified_manip_agents = sum(
        1 for k, v in agents.items()
        if k not in DESCRIPTIVE_AGENTS
        and is_agent_available(v)
        and normalize_v2_verdict(v.get("verdict"), k) == MANIPULATION
        and bool(v.get("evidence_verified"))
    )
    explicit_benign_agents = sum(
        1 for k, v in agents.items()
        if k not in DESCRIPTIVE_AGENTS
        and is_agent_available(v)
        and normalize_v2_verdict(v.get("verdict"), k) == BENIGN
    )
    n_groups = int(evidence_groups.get("independent_evidence_groups", 0))

    context_res = agents.get("context") or {}
    context_label = str(context_res.get("label", "")).strip().lower()
    context_suspicious = (
        is_agent_available(context_res) and context_label == "suspicious / adversarial"
    )

    judge_ok = isinstance(judge, dict) and judge.get("status") != "error"
    judge_decision = judge.get("decision") if judge_ok else None
    judge_verified_support = bool(
        judge.get("supporting_evidence_verified")
        if "supporting_evidence_verified" in judge
        else bool(judge.get("supporting_evidence") or judge.get("evidence"))
    )
    judge_has_benign_reading = bool(
        str(judge.get("strongest_benign_reading") or "").strip()
    )

    meta_ok = isinstance(meta, dict) and meta.get("status") not in ("error", "degraded")
    meta_rejected = _meta_audit_rejected(meta)

    skipped_outside_band = bool(analysis.get("skipped_agents_outside_band", False))

    condition_counts: Dict[str, Any] = {
        "p_manipulative": round(p_manip, 6),
        "roberta_label": roberta_label,
        "available_non_descriptive_agents": available_non_desc,
        "verified_manipulation_agents": verified_manip_agents,
        "required_n_rescue": n_rescue,
        "independent_evidence_groups": n_groups,
        "required_g_rescue": g_rescue,
        "explicit_benign_agents": explicit_benign_agents,
        "required_m_veto": m_veto,
        "context_suspicious_adversarial": context_suspicious,
        "judge_ok": judge_ok,
        "judge_decision": judge_decision,
        "judge_verified_supporting_evidence": judge_verified_support,
        "judge_has_benign_reading": judge_has_benign_reading,
        "meta_ok": meta_ok,
        "meta_audit_rejected": meta_rejected,
    }

    def _result(
        decision: str,
        path: str,
        overridden: bool,
        reason: Optional[str],
        status: str = "ok",
        requires_review: bool = False,
        conf_source: str = "roberta_probability",
    ) -> Dict[str, Any]:
        return {
            "final_decision": decision,
            "confidence": _roberta_confidence(decision, p_manip),
            "confidence_source": conf_source,
            "decision_path": path,
            "roberta_overridden": overridden,
            "override_reason": reason,
            "gate_params": {
                "lo": lo, "hi": hi, "n_rescue": n_rescue,
                "g_rescue": g_rescue, "m_veto": m_veto,
                "allow_override": allow_override,
                "calibrated": not uncalibrated,
            },
            "uncalibrated": uncalibrated,
            "condition_counts": condition_counts,
            "status": status,
            "requires_human_review": requires_review,
        }

    # Confident band: RoBERTa stands unconditionally
    if p_manip <= lo or p_manip >= hi:
        # Even if agents ran and failed, RoBERTa is outside the band;
        # if agents were NOT skipped and judge/meta failed, mark degraded for safety.
        if not skipped_outside_band and (not judge_ok or not meta_ok or available_non_desc < MIN_VALID_AGENT_VERDICTS):
            return _result(
                roberta_label, "roberta_confident", False, None,
                status="degraded", requires_review=True,
            )
        return _result(roberta_label, "roberta_confident", False, None)

    # Inside (lo, hi) band: check for pipeline failure -> degraded RoBERTa fallback
    if not judge_ok or not meta_ok or available_non_desc < MIN_VALID_AGENT_VERDICTS:
        return _result(
            roberta_label,
            "roberta_stands",
            False,
            "Fallback to RoBERTa due to Judge, Meta-Judge, or specialist failure (unverified).",
            status="degraded",
            requires_review=True,
        )

    if not allow_override:
        return _result(roberta_label, "roberta_stands", False, "Override disabled by gate_params.")

    # RESCUE: RoBERTa negative -> manipulation
    if roberta_label == "no_manipulation":
        rescue_ok = (
            verified_manip_agents >= n_rescue
            and n_groups >= g_rescue
            and judge_decision == "manipulation"
            and judge_verified_support
            and not meta_rejected
        )
        if rescue_ok:
            return _result(
                "manipulation",
                "rescue",
                True,
                (
                    f"Rescued RoBERTa negative (p={p_manip:.3f}): "
                    f"{verified_manip_agents}>={n_rescue} verified manipulation agents, "
                    f"{n_groups}>={g_rescue} evidence groups, Judge+Meta-Judge verified."
                ),
                conf_source="roberta_probability_override",
            )
        return _result(roberta_label, "roberta_stands", False, None)

    # VETO: RoBERTa positive -> no_manipulation
    veto_ok = (
        explicit_benign_agents >= m_veto
        and not context_suspicious
        and judge_decision == "no_manipulation"
        and judge_has_benign_reading
        and not meta_rejected
    )
    if veto_ok:
        return _result(
            "no_manipulation",
            "veto",
            True,
            (
                f"Vetoed RoBERTa positive (p={p_manip:.3f}): "
                f"{explicit_benign_agents}>={m_veto} explicit benign agents, "
                "Context not suspicious, Judge benign reading verified by Meta-Judge."
            ),
            conf_source="roberta_probability_override",
        )
    return _result(roberta_label, "roberta_stands", False, None)
