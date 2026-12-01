import json
import abc
import math
from typing import Dict, Any, List, Optional
from services.llm_service import call_llm, redact, record_parse_retry
from agents.verdicts import V2_ALLOWED_VERDICTS


def _parse_valid_confidence(value: Any, field_name: str = "confidence") -> float:
    """Strict confidence parser: must be a finite number in [0.0, 1.0]."""
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a float, not bool")
    if isinstance(value, str) and not value.strip():
        raise ValueError(f"{field_name} is empty")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} is not numeric: {value!r}") from exc
    if not math.isfinite(num) or num < 0.0 or num > 1.0:
        raise ValueError(f"{field_name} out of [0, 1] range: {num!r}")
    return num


def _to_float_lenient(value: Any, default: float = 0.0) -> float:
    """Lenient float parsing for optional legacy fields such as risk_contribution."""
    if isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(num):
        return default
    return max(0.0, min(1.0, num))


class BaseAgent(abc.ABC):
    """
    BaseAgent abstract class for the Digital Manipulation Detection System.
    All specialized agents inherit from this class.
    """

    def __init__(
        self,
        agent_name: str,
        system_prompt_template: str,
        user_prompt_template: str,
        v2_system_prompt_template: Optional[str] = None,
        v2_user_prompt_template: Optional[str] = None,
    ):
        self.agent_name = agent_name
        self.system_prompt_template = system_prompt_template
        self.user_prompt_template = user_prompt_template
        self.v2_system_prompt_template = v2_system_prompt_template
        self.v2_user_prompt_template = v2_user_prompt_template

    @abc.abstractmethod
    def get_labels(self) -> List[str]:
        """Return the list of valid psychological/tactical labels specific to this agent."""
        pass

    def get_v2_labels(self) -> List[str]:
        """Return allowed labels in v2 mode (defaults to get_labels())."""
        return self.get_labels()

    def _active_templates(self, pipeline_version: str = "legacy") -> tuple[str, str]:
        if pipeline_version == "v2" and self.v2_system_prompt_template and self.v2_user_prompt_template:
            return self.v2_system_prompt_template, self.v2_user_prompt_template
        return self.system_prompt_template, self.user_prompt_template

    def build_prompt(self, text: str, pipeline_version: str = "legacy", **kwargs) -> str:
        """
        Builds the complete prompt string using the templates.
        """
        labels = self.get_v2_labels() if pipeline_version == "v2" else self.get_labels()
        labels_str = ", ".join(labels)
        system_prompt, user_tmpl = self._active_templates(pipeline_version)

        user_prompt = user_tmpl.format(
            text=text,
            labels=labels_str,
            **kwargs
        )

        return f"System Instruction:\n{system_prompt}\n\nUser Input:\n{user_prompt}"

    def call_llm(self, prompt: str) -> str:
        """Call Gemini via llm_service. Agents never import the SDK directly."""
        return call_llm(prompt)

    def parse_response(self, response_text: str, pipeline_version: str = "legacy") -> Dict[str, Any]:
        """
        Parses the raw model output text and returns a standardized JSON structure.
        Validates label against allowed labels, confidence in [0, 1], evidence as
        list[str], and verdict (if present) against V2_ALLOWED_VERDICTS.
        """
        cleaned = response_text.strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        elif cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()

        standard_response: Dict[str, Any] = {
            "agent_name": self.agent_name,
            "label": "Unknown",
            "confidence": 0.0,
            "reasoning": "Failed to parse model response.",
            "evidence": [],
            "risk_contribution": 0.0,
        }

        allowed_labels = self.get_v2_labels() if pipeline_version == "v2" else self.get_labels()
        allowed_map = {lbl.strip().lower(): lbl for lbl in allowed_labels}

        try:
            data = json.loads(cleaned)
            if not isinstance(data, dict):
                raise ValueError("response is not a JSON object")

            raw_label = data.get("label")
            if raw_label is None or not isinstance(raw_label, str) or not raw_label.strip():
                raise ValueError("missing or empty label")
            norm_label_key = raw_label.strip().lower()
            if norm_label_key not in allowed_map:
                raise ValueError(f"invalid label {raw_label!r} not in {allowed_labels}")
            standard_response["label"] = allowed_map[norm_label_key]

            if "confidence" not in data:
                raise ValueError("missing confidence")
            standard_response["confidence"] = _parse_valid_confidence(data.get("confidence"))

            standard_response["reasoning"] = str(data.get("reasoning", ""))

            evidence = data.get("evidence", [])
            if not isinstance(evidence, list) or not all(isinstance(item, str) for item in evidence):
                raise ValueError("evidence must be a list of strings")
            standard_response["evidence"] = list(evidence)

            standard_response["risk_contribution"] = _to_float_lenient(data.get("risk_contribution", 0.0))

            if "verdict" in data and data.get("verdict") is not None:
                raw_verdict = data.get("verdict")
                if not isinstance(raw_verdict, str) or raw_verdict.strip().lower() not in V2_ALLOWED_VERDICTS:
                    raise ValueError(f"invalid verdict {raw_verdict!r}")
                standard_response["verdict"] = raw_verdict.strip().lower()
            elif pipeline_version == "v2":
                standard_response["verdict"] = None

            if pipeline_version == "v2":
                benign_reading = data.get("benign_reading", "")
                standard_response["benign_reading"] = str(benign_reading) if benign_reading is not None else ""
                for extra_key in (
                    "supporting_evidence",
                    "opposing_evidence",
                    "strongest_benign_reading",
                    "disagrees_with_roberta",
                    "audit_passed",
                    "audit_issues",
                ):
                    if extra_key in data:
                        standard_response[extra_key] = data[extra_key]

        except (json.JSONDecodeError, ValueError, TypeError) as e:
            # The raw model output and the parser error go to the backend log only;
            # the result carries a safe message (never the raw response).
            print(f"[{self.agent_name}] Response parse error: {type(e).__name__}: {e} | "
                  f"raw response: {redact(response_text)[:500]!r}")
            standard_response["label"] = "Unknown"
            standard_response["confidence"] = 0.0
            standard_response["evidence"] = []
            standard_response["risk_contribution"] = 0.0
            standard_response["reasoning"] = "The analysis model returned a response that could not be parsed."
            standard_response["available"] = False
            standard_response["status"] = "error"
            standard_response["error"] = "The analysis model returned a response that could not be parsed."
            if pipeline_version == "v2":
                standard_response["verdict"] = None

        return standard_response

    def analyze(self, text: str, pipeline_version: str = "legacy", **kwargs) -> Dict[str, Any]:
        """
        Orchestrates prompt creation, model invocation, and response parsing.
        Retries once if the first LLM response produces invalid JSON or invalid fields.
        """
        prompt = self.build_prompt(text, pipeline_version=pipeline_version, **kwargs)

        for attempt in range(1, 3):
            raw_response = self.call_llm(prompt)
            result = self.parse_response(raw_response, pipeline_version=pipeline_version)
            if result.get("status") != "error" and result.get("label", "Unknown") != "Unknown":
                return result
            if attempt == 1:
                record_parse_retry()
                print(f"[{self.agent_name}] JSON parse failed, retrying...")

        return result
