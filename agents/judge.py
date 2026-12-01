import json
from typing import List, Dict, Any
from .base import BaseAgent
from services.llm_service import record_parse_retry
from .prompts import JUDGE_SYSTEM_PROMPT, JUDGE_USER_PROMPT
from .prompts_v2 import JUDGE_V2_SYSTEM_PROMPT, JUDGE_V2_USER_PROMPT
from .verdicts import (
    build_compact_summary,
    extract_allowed_source_texts,
    normalize_evidence_text,
    verify_quote,
)

# Decision used when the Judge / Meta Judge could not produce a valid verdict.
INCONCLUSIVE = "inconclusive"

class JudgeAgent(BaseAgent):
    """
    JudgeAgent combines evidence from all specialty reasoning agents and calculates
    an overall manipulation decision and confidence score.
    """

    def __init__(self):
        super().__init__(
            agent_name="Judge Agent",
            system_prompt_template=JUDGE_SYSTEM_PROMPT,
            user_prompt_template=JUDGE_USER_PROMPT,
            v2_system_prompt_template=JUDGE_V2_SYSTEM_PROMPT,
            v2_user_prompt_template=JUDGE_V2_USER_PROMPT,
        )

    def get_labels(self) -> List[str]:
        return [
            "manipulation",
            "no_manipulation"
        ]

    @staticmethod
    def failure_result(error: str) -> Dict[str, Any]:
        """Result used when the Judge could not produce a valid decision.

        The decision is "inconclusive" (never "no_manipulation") so a failed
        analysis cannot be mistaken for clean content.  Same keys as a normal
        result, plus ``status`` and ``error``.
        """
        error = str(error)[:300]
        return {
            "decision": INCONCLUSIVE,
            "confidence": 0.0,
            "reasoning": f"Judge could not produce a decision: {error}",
            "evidence": [],
            "summary": "Judge analysis inconclusive - no decision could be made. This is NOT a clean result.",
            "status": "error",
            "error": error,
        }

    def analyze(self, analysis: Dict[str, Any], pipeline_version: str = "legacy") -> Dict[str, Any]:
        """Produce one decision from the already-completed shared analysis.

        The Judge deliberately receives no raw service or agent objects.  Its only
        input is the shared analysis dictionary assembled by the orchestrator.
        """
        if not isinstance(analysis, dict):
            raise TypeError("JudgeAgent.analyze expects the shared analysis dictionary.")

        if pipeline_version == "v2":
            findings_payload = build_compact_summary(analysis, include_judge=False)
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

        # Two attempts without a valid label: report inconclusive, never a default verdict.
        if parsed.get("status") == "error" or parsed.get("label") not in self.get_labels():
            # Technical detail -> backend log only; the result carries a safe message.
            print(f"[{self.agent_name}] Invalid decision label after 2 attempts: {parsed.get('label')!r}")
            return self.failure_result("The analysis model returned an invalid response.")

        out: Dict[str, Any] = {
            "decision": parsed.get("label", "no_manipulation"),
            "confidence": parsed.get("confidence", 0.0),
            "reasoning": parsed.get("reasoning", "Failed to produce a judge decision."),
            "evidence": parsed.get("evidence", []),
            "summary": (
                f"Judge decision: {parsed.get('label', 'no_manipulation')} "
                f"({parsed.get('confidence', 0.0) * 100:.1f}% confidence)."
            ),
        }

        if pipeline_version == "v2":
            supporting = parsed.get("supporting_evidence")
            if not isinstance(supporting, list):
                supporting = list(out["evidence"])
            supporting = [str(s) for s in supporting if isinstance(s, str)]
            opposing = parsed.get("opposing_evidence")
            if not isinstance(opposing, list):
                opposing = []
            opposing = [str(s) for s in opposing if isinstance(s, str)]
            benign_reading = str(parsed.get("strongest_benign_reading") or "").strip()

            sources = extract_allowed_source_texts(
                str(analysis.get("text_analyzed", "")),
                analysis.get("vision_output"),
            )
            norm_sources = [normalize_evidence_text(s) for s in sources if normalize_evidence_text(s)]
            combined = " ".join(norm_sources)
            if combined and combined not in norm_sources:
                norm_sources.append(combined)
            verified_supporting = [q for q in supporting if verify_quote(q, norm_sources)]

            out["supporting_evidence"] = supporting
            out["verified_supporting_evidence"] = verified_supporting
            out["supporting_evidence_verified"] = bool(verified_supporting)
            out["opposing_evidence"] = opposing
            out["strongest_benign_reading"] = benign_reading
            out["disagrees_with_roberta"] = bool(parsed.get("disagrees_with_roberta", False))

        return out
