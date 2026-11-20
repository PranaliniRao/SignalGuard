import json
from typing import List, Dict, Any
from .base import BaseAgent
from .prompts import JUDGE_SYSTEM_PROMPT, JUDGE_USER_PROMPT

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
            user_prompt_template=JUDGE_USER_PROMPT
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

    def analyze(self, analysis: Dict[str, Any]) -> Dict[str, Any]:
        """Produce one decision from the already-completed shared analysis.

        The Judge deliberately receives no raw service or agent objects.  Its only
        input is the shared analysis dictionary assembled by the orchestrator.
        """
        if not isinstance(analysis, dict):
            raise TypeError("JudgeAgent.analyze expects the shared analysis dictionary.")

        prompt = self.build_prompt(
            text=str(analysis.get("text_analyzed", "")),
            agent_findings=json.dumps(analysis, ensure_ascii=False, indent=2, default=str),
        )

        parsed: Dict[str, Any] = {}
        for attempt in range(1, 3):
            parsed = self.parse_response(self.call_llm(prompt))
            if parsed.get("label") in self.get_labels():
                break
            if attempt == 1:
                print(f"[{self.agent_name}] JSON parse failed, retrying...")

        # Two attempts without a valid label: report inconclusive, never a default verdict.
        if parsed.get("label") not in self.get_labels():
            # Technical detail -> backend log only; the result carries a safe message.
            print(f"[{self.agent_name}] Invalid decision label after 2 attempts: {parsed.get('label')!r}")
            return self.failure_result("The analysis model returned an invalid response.")

        return {
            "decision": parsed.get("label", "no_manipulation"),
            "confidence": parsed.get("confidence", 0.0),
            "reasoning": parsed.get("reasoning", "Failed to produce a judge decision."),
            "evidence": parsed.get("evidence", []),
            "summary": (
                f"Judge decision: {parsed.get('label', 'no_manipulation')} "
                f"({parsed.get('confidence', 0.0) * 100:.1f}% confidence)."
            ),
        }
