import json
from typing import Any, Dict, List, Optional
from .base import BaseAgent
from services.llm_service import record_parse_retry
from .judge import INCONCLUSIVE
from .prompts import META_JUDGE_SYSTEM_PROMPT, META_JUDGE_USER_PROMPT
from .prompts_v2 import META_JUDGE_V2_SYSTEM_PROMPT, META_JUDGE_V2_USER_PROMPT
from .verdicts import (
    BENIGN_LABELS as _BENIGN_LABELS,
    MANIPULATION,
    MANIPULATION_LABELS as _MANIPULATION_LABELS,
    MIN_VALID_AGENT_VERDICTS,
    agent_verdict,
    build_compact_summary,
    normalize_verdict,
)


def _is_manipulative_label(label: str) -> bool:
    return normalize_verdict(label) == MANIPULATION


class MetaJudgeAgent(BaseAgent):
    """
    MetaJudgeAgent is the final decision authority.
    It receives the complete shared analysis dictionary and resolves conflicts
    between agents, RoBERTa, Emotion, and the Judge.
    It never calls any service or agent.
    """

    def __init__(self):
        super().__init__(
            agent_name="Meta Judge Agent",
            system_prompt_template=META_JUDGE_SYSTEM_PROMPT,
            user_prompt_template=META_JUDGE_USER_PROMPT,
            v2_system_prompt_template=META_JUDGE_V2_SYSTEM_PROMPT,
            v2_user_prompt_template=META_JUDGE_V2_USER_PROMPT,
        )

    def get_labels(self) -> List[str]:
        return ["manipulation", "no_manipulation"]

    # ------------------------------------------------------------------
    # Pre-LLM conflict detection (deterministic, fast)
    # ------------------------------------------------------------------

    def _compute_agreement(
        self,
        analysis: Dict[str, Any],
        final_manipulative: Optional[bool] = None,
        pipeline_version: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Deterministically compute agreement between the *valid* verdicts.
        Note: in v2, agreement is post-hoc metadata and is NOT an input to the
        final gate decision, and the Emotion classifier vote is removed.

        Sources that cast a vote: RoBERTa, (Emotion in legacy mode only),
        the Judge (only if it produced a decision) and every specialist agent that
        responded with a recognised verdict. Failed / unavailable agents,
        unrecognised labels and the descriptive Relationship agent abstain - they
        are never counted as benign votes or as conflicts.
        """
        pv = pipeline_version or analysis.get("pipeline_version", "legacy")
        signals: List[tuple[str, bool]] = []

        # RoBERTa — prefer the explicit boolean flag, else normalise the label.
        roberta = analysis.get("roberta_output") or {}
        if isinstance(roberta.get("is_manipulative"), bool):
            signals.append(("RoBERTa", roberta["is_manipulative"]))
        elif roberta.get("label"):
            verdict = normalize_verdict(roberta["label"])
            if verdict:
                signals.append(("RoBERTa", verdict == MANIPULATION))

        # Emotion — removed in v2; kept in legacy only for backward compatibility.
        if pv != "v2":
            emotion = analysis.get("emotion_output") or {}
            primary = str(emotion.get("primary_emotion") or "neutral")
            signals.append(("Emotion", primary.lower() not in ("neutral", "joy", "surprise")))

        # Judge — a failed / inconclusive Judge casts no vote.
        judge = analysis.get("judge") or {}
        if judge.get("decision") and judge.get("status") != "error":
            verdict = normalize_verdict(judge["decision"])
            if verdict:
                signals.append(("Judge", verdict == MANIPULATION))

        # Specialist agents — only valid verdicts vote.
        valid_agents = 0
        for agent_key, agent_result in (analysis.get("agents") or {}).items():
            verdict = agent_verdict(agent_key, agent_result, pipeline_version=pv)
            if verdict:
                valid_agents += 1
                signals.append((agent_key, verdict == MANIPULATION))

        manip_count = sum(1 for _, v in signals if v)
        benign_count = len(signals) - manip_count
        if manip_count > benign_count:
            majority = "manipulation"
        elif benign_count > manip_count:
            majority = "benign"
        else:
            majority = "tie"

        insufficient = valid_agents < MIN_VALID_AGENT_VERDICTS
        result = {
            "agreement_score": 0.0,
            "conflicting_agents": [],
            "majority": majority,
            "majority_manipulative": majority == "manipulation",
            "manipulation_votes": manip_count,
            "benign_votes": benign_count,
            "valid_signals": len(signals),
            "valid_agents": valid_agents,
            "insufficient": insufficient,
        }
        if insufficient or not signals:
            return result

        if final_manipulative is None:
            reference = {"manipulation": True, "benign": False}.get(majority)
        else:
            reference = bool(final_manipulative)

        if reference is None:  # exact tie and no final decision to measure against
            result["agreement_score"] = round(max(manip_count, benign_count) / len(signals), 3)
            return result

        result["agreement_score"] = round(sum(1 for _, v in signals if v == reference) / len(signals), 3)
        result["conflicting_agents"] = [name for name, v in signals if v != reference]
        return result

    # ------------------------------------------------------------------
    # Failure handling
    # ------------------------------------------------------------------

    def failure_result(
        self, analysis: Dict[str, Any], error: str, pipeline_version: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Result used when the Meta Judge LLM step failed or returned an invalid label.

        A failure is never reported as a clean verdict. A genuine *positive*
        finding is preserved - the Judge's own "manipulation" decision, else a
        CLEAR manipulative majority of the valid signals - and flagged
        status="degraded" (unverified, confidence unavailable).
        Otherwise the result is "inconclusive" (status="error"): an exact tie, a
        benign majority, or too few valid agent verdicts all end here.
        Every failure result sets requires_human_review=True.

        ``error`` must already be a SAFE message (see services.llm_service.public_error).
        """
        pv = pipeline_version or analysis.get("pipeline_version", "legacy")
        error = str(error)[:300]

        try:
            pre = self._compute_agreement(analysis, pipeline_version=pv)
        except Exception:
            pre = {
                "agreement_score": 0.0, "conflicting_agents": [], "majority": "tie",
                "majority_manipulative": False, "manipulation_votes": 0, "benign_votes": 0,
                "valid_signals": 0, "valid_agents": 0, "insufficient": True,
            }

        judge = analysis.get("judge") or {}
        judge_positive = (
            isinstance(judge, dict)
            and judge.get("status") != "error"
            and normalize_verdict(judge.get("decision")) == MANIPULATION
        )
        clear_majority = pre["majority"] == "manipulation" and not pre["insufficient"]

        if judge_positive or clear_majority:
            source = "judge" if judge_positive else "majority_vote"
            try:
                agree = self._compute_agreement(analysis, True, pipeline_version=pv)
            except Exception:
                agree = pre
            return {
                "final_decision": "manipulation",
                "confidence": 0.0,
                "agreement_score": agree["agreement_score"],
                "conflicting_agents": agree["conflicting_agents"],
                "evidence": [],
                "reasoning": (
                    f"Meta Judge unavailable ({error}). Fell back to {source}; "
                    "this result was not verified by the Meta Judge. Human review required."
                ),
                "final_summary": (
                    f"Meta Judge unavailable - fell back to {source}: manipulation "
                    "(unverified, confidence not available). Human review required."
                ),
                "status": "degraded",
                "error": error,
                "fallback": source,
                "requires_human_review": True,
                "valid_signals": agree["valid_signals"],
                "agreement_insufficient": agree["insufficient"],
            }

        fallback = None
        agreement_score = 0.0
        if pre["insufficient"]:
            note = "Too few valid agent verdicts were available for a fallback vote."
        elif pre["majority"] == "tie":
            fallback = "tie"
            agreement_score = pre["agreement_score"]
            note = (
                f"The fallback vote was an exact tie ({pre['manipulation_votes']} manipulation vs "
                f"{pre['benign_votes']} benign signals), so no verdict can be given."
            )
        else:
            note = (
                "The fallback vote favoured no manipulation, but a failed analysis is "
                "never reported as a clean result."
            )

        return {
            "final_decision": INCONCLUSIVE,
            "confidence": 0.0,
            "agreement_score": agreement_score,
            "conflicting_agents": [],
            "reasoning": f"Meta Judge could not produce a final decision ({error}). {note} Human review required.",
            "final_summary": (
                "Meta Judge analysis inconclusive - no final decision could be made. "
                "This is NOT a clean result. Human review required."
            ),
            "status": "error",
            "error": error,
            "fallback": fallback,
            "requires_human_review": True,
            "valid_signals": pre["valid_signals"],
            "agreement_insufficient": pre["insufficient"],
        }

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def analyze(self, analysis: Dict[str, Any], pipeline_version: str = "legacy") -> Dict[str, Any]:
        """
        Produce the final decision (or v2 audit) from the completed shared analysis dictionary.
        Never calls any service, model, or agent.
        """
        if not isinstance(analysis, dict):
            raise TypeError("MetaJudgeAgent.analyze expects the shared analysis dictionary.")

        if pipeline_version == "v2":
            findings_payload = build_compact_summary(analysis, include_judge=True)
        else:
            findings_payload = analysis

        prompt = self.build_prompt(
            text=str(analysis.get("text_analyzed", "")),
            pipeline_version=pipeline_version,
            agent_findings=json.dumps(findings_payload, ensure_ascii=False, indent=2, default=str),
        )

        parsed: Dict[str, Any] = {}
        for attempt in range(1, 3):
            parsed = self.parse_response(self.call_llm(prompt), pipeline_version=pipeline_version)
            if parsed.get("status") != "error" and parsed.get("label") in self.get_labels():
                break
            if attempt == 1:
                record_parse_retry()
                print(f"[{self.agent_name}] JSON parse failed, retrying...")

        # Invalid response: never fall back to a clean verdict (see failure_result)
        final_label = parsed.get("label")
        if parsed.get("status") == "error" or final_label not in self.get_labels():
            # Technical detail -> backend log only; the result carries a safe message.
            print(f"[{self.agent_name}] Invalid decision label after 2 attempts: {final_label!r}")
            return self.failure_result(
                analysis, "The analysis model returned an invalid response.", pipeline_version=pipeline_version
            )

        # Agreement is computed from the valid verdicts only (never taken from the
        # LLM's self-reported numbers) and measured against the final decision.
        pre = self._compute_agreement(analysis, final_label == "manipulation", pipeline_version=pipeline_version)
        agreement_score = pre["agreement_score"]
        conflicting_agents = pre["conflicting_agents"]

        out: Dict[str, Any] = {
            "final_decision": final_label,
            "confidence": parsed.get("confidence", 0.0),
            "agreement_score": agreement_score,
            "conflicting_agents": conflicting_agents,
            "evidence": parsed.get("evidence", []),
            "reasoning": parsed.get("reasoning", "Meta Judge could not produce reasoning."),
            "final_summary": (
                f"Meta Judge final decision: {final_label} "
                f"({parsed.get('confidence', 0.0) * 100:.1f}% confidence, "
                f"agreement score: {agreement_score:.2f})."
            ) if not pre["insufficient"] else (
                f"Meta Judge final decision: {final_label} "
                f"({parsed.get('confidence', 0.0) * 100:.1f}% confidence, "
                "agreement score unavailable: too few valid agent verdicts)."
            ),
            "requires_human_review": pre["insufficient"],
            "valid_signals": pre["valid_signals"],
            "agreement_insufficient": pre["insufficient"],
        }

        if pipeline_version == "v2":
            raw_issues = parsed.get("audit_issues")
            out["audit_passed"] = bool(parsed.get("audit_passed", True))
            out["audit_issues"] = [str(x) for x in raw_issues] if isinstance(raw_issues, list) else []

        return out
