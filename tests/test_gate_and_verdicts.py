"""
Offline unit & integration tests for the v2 evidence-gated SignalGuard pipeline.
All LLM / RoBERTa / Emotion / Vision services are mocked (see conftest.py).
"""

import json
import os

import pytest

from agents.base import BaseAgent
from agents.gate import evaluate_gate
from agents.intent import IntentAgent
from agents.metajudge import MetaJudgeAgent
from agents.prompts_v2 import compute_prompt_hash
from agents.verdicts import (
    BENIGN,
    MANIPULATION,
    UNCERTAIN,
    agent_verdict,
    build_integrity,
    extract_allowed_source_texts,
    group_verified_evidence,
    normalize_v2_verdict,
    normalize_verdict,
    verify_agent_evidence,
)
from conftest import AGENT_KEYS, DEFAULT_AGENT_LABELS, FakeAPIError, make_analysis
from evaluation.replay_gate import replay_records
from services.report_service import _executive_summary, generate_report


# =============================================================================
# 1. v2 Verdict semantics
# =============================================================================
class TestV2VerdictSemantics:
    @pytest.mark.parametrize("desc_label", ["empathy", "hope", "fear", "grief", "anger", "persuasion", "money"])
    def test_descriptive_labels_never_vote_in_v2(self, desc_label):
        # Missing verdict -> abstains even if label is in legacy MANIPULATION_LABELS
        assert agent_verdict("intent", {"label": desc_label}, pipeline_version="v2") is None
        # Uncertain verdict -> abstains
        assert agent_verdict("intent", {"label": desc_label, "verdict": "uncertain"}, pipeline_version="v2") is None
        # Explicit benign verdict -> benign even with descriptive label
        assert agent_verdict("intent", {"label": desc_label, "verdict": "benign"}, pipeline_version="v2") == BENIGN
        # Explicit manipulation verdict -> manipulation
        assert agent_verdict("intent", {"label": desc_label, "verdict": "manipulation"}, pipeline_version="v2") == MANIPULATION

    def test_missing_or_invalid_verdict_abstains(self):
        assert normalize_v2_verdict(None, "intent") is None
        assert normalize_v2_verdict("maybe", "intent") is None
        assert normalize_v2_verdict("uncertain", "intent") is None
        assert normalize_v2_verdict("manipulation", "relationship") is None


# =============================================================================
# 2. Evidence verification & span-overlap deduplication
# =============================================================================
class TestEvidenceVerification:
    def test_exact_quote_passes_and_normalizes_whitespace_case_quotes(self):
        text = "If you   loved me, you\u2019d send \u201cthe money\u201d right now!"
        res = {"label": "guilt tripping", "verdict": "manipulation", "evidence": ["if you loved me, you'd send \"the money\""]}
        out = verify_agent_evidence(res, [text], agent_key="strategy")
        assert out["verdict"] == MANIPULATION
        assert out["evidence_verified"] is True
        assert len(out["verified_evidence"]) == 1

    def test_fabricated_quote_downgrades_to_uncertain(self):
        text = "Hey, can you pick up milk on the way home?"
        res = {"label": "fear induction", "verdict": "manipulation", "evidence": ["you will regret this forever"]}
        out = verify_agent_evidence(res, [text], agent_key="intent")
        assert out["verdict"] == UNCERTAIN
        assert out["evidence_verified"] is False
        assert out["verified_evidence"] == []

    def test_image_input_accepts_qwen_text_fields(self):
        vision = {
            "ocr_text": "Act fast!",
            "visual_facts": {"scene_description": "Red countdown timer"},
            "psychological_observations": {"urgency_cues": ["Limited time offer"]},
        }
        sources = extract_allowed_source_texts("Act fast!", vision)
        res = {"label": "urgency tactics", "verdict": "manipulation", "evidence": ["Red countdown timer", "Limited time offer"]}
        out = verify_agent_evidence(res, sources, agent_key="strategy")
        assert out["verdict"] == MANIPULATION
        assert out["evidence_verified"] is True

    def test_evidence_group_deduplication(self):
        text = "Send the money now or you will lose everything forever."
        agents = {
            "intent": {"verdict": "manipulation", "evidence_verified": True, "verified_evidence": ["Send the money now"]},
            "strategy": {"verdict": "manipulation", "evidence_verified": True, "verified_evidence": ["money now or you will lose"]},
            "motive": {"verdict": "manipulation", "evidence_verified": True, "verified_evidence": ["Send the money now"]},
            "bias": {"verdict": "manipulation", "evidence_verified": True, "verified_evidence": ["lose everything forever"]},
        }
        # First 3 overlap around "money now"; "lose everything forever" overlaps "money now or you will lose" -> all merge into 1 group!
        g1 = group_verified_evidence(agents, text)
        assert g1["independent_evidence_groups"] == 1
        assert g1["agents_per_group"] == [4]

        # Disjoint spans -> 2 groups
        agents2 = {
            "intent": {"verdict": "manipulation", "evidence_verified": True, "verified_evidence": ["Send the money"]},
            "strategy": {"verdict": "manipulation", "evidence_verified": True, "verified_evidence": ["lose everything forever"]},
        }
        g2 = group_verified_evidence(agents2, text)
        assert g2["independent_evidence_groups"] == 2
        assert g2["agents_per_group"] == [1, 1]


# =============================================================================
# 3. BaseAgent validation
# =============================================================================
class TestBaseAgentValidation:
    agent = IntentAgent()

    @pytest.mark.parametrize("bad_conf", [-0.1, 1.5, float("nan"), float("inf"), "high", True])
    def test_invalid_confidence_rejected_as_unavailable(self, bad_conf):
        raw = json.dumps({"label": "fear induction", "confidence": bad_conf, "evidence": ["x"], "reasoning": "r"})
        parsed = self.agent.parse_response(raw)
        assert parsed["status"] == "error"
        assert parsed["available"] is False
        assert parsed["label"] == "Unknown"

    def test_missing_label_is_unknown_not_none(self):
        raw = json.dumps({"confidence": 0.9, "evidence": [], "reasoning": "r"})
        parsed = self.agent.parse_response(raw)
        assert parsed["label"] == "Unknown"
        assert parsed["status"] == "error"
        assert parsed["available"] is False

    def test_invalid_label_rejected(self):
        raw = json.dumps({"label": "made_up_label", "confidence": 0.9, "evidence": [], "reasoning": "r"})
        parsed = self.agent.parse_response(raw)
        assert parsed["status"] == "error"
        assert parsed["available"] is False

    def test_non_list_evidence_rejected(self):
        raw = json.dumps({"label": "none", "confidence": 0.9, "evidence": [123], "reasoning": "r"})
        parsed = self.agent.parse_response(raw)
        assert parsed["status"] == "error"
        assert parsed["available"] is False

    def test_invalid_verdict_rejected(self):
        raw = json.dumps({"label": "none", "verdict": "maybe", "confidence": 0.9, "evidence": [], "reasoning": "r"})
        parsed = self.agent.parse_response(raw, pipeline_version="v2")
        assert parsed["status"] == "error"
        assert parsed["available"] is False
        assert parsed["verdict"] is None


# =============================================================================
# 4. Deterministic evidence gate
# =============================================================================
def _v2_analysis(
    *,
    p_manip: float = 0.55,
    manip_agents: int = 0,
    benign_agents: int = 0,
    n_groups: int = 0,
    context_label: str = "formal / standard communication",
    judge_decision: str = "manipulation",
    judge_verified: bool = True,
    judge_benign_reading: str = "Could be urgent factual warning.",
    judge_status: str = "ok",
    meta_status: str = "ok",
    meta_audit_passed: bool = True,
):
    keys = ["intent", "vulnerability", "emotion_exploitation", "strategy", "motive", "bias"]
    agents = {}
    for i, k in enumerate(keys):
        if i < manip_agents:
            agents[k] = {"available": True, "label": "fear", "verdict": "manipulation", "evidence_verified": True}
        elif i < manip_agents + benign_agents:
            agents[k] = {"available": True, "label": "none", "verdict": "benign", "evidence_verified": True}
        else:
            agents[k] = {"available": True, "label": "none", "verdict": "uncertain", "evidence_verified": True}
    agents["context"] = {
        "available": True,
        "label": context_label,
        "verdict": "manipulation" if context_label == "suspicious / adversarial" else "benign",
        "evidence_verified": True,
    }
    agents["relationship"] = {"available": True, "label": "stranger", "verdict": None}

    is_m = p_manip >= 0.5
    return {
        "pipeline_version": "v2",
        "p_manipulative": p_manip,
        "roberta_output": {
            "label": "manipulative" if is_m else "non_manipulative",
            "is_manipulative": is_m,
            "confidence": p_manip if is_m else (1.0 - p_manip),
            "probabilities": {"manipulative": p_manip, "non_manipulative": 1.0 - p_manip},
        },
        "agents": agents,
        "evidence_groups": {"independent_evidence_groups": n_groups, "agents_per_group": [1] * n_groups},
        "judge": {
            "decision": judge_decision,
            "status": judge_status,
            "supporting_evidence_verified": judge_verified,
            "strongest_benign_reading": judge_benign_reading,
        },
        "meta_judge": {
            "final_decision": judge_decision,
            "status": meta_status,
            "audit_passed": meta_audit_passed,
        },
    }


class TestDeterministicGate:
    params = {"lo": 0.10, "hi": 0.90, "n_rescue": 4, "g_rescue": 2, "m_veto": 4, "calibrated": True}

    def test_confident_band_blocks_all_overrides(self):
        # RoBERTa confident negative (0.05 <= 0.10) even with 5 manip agents -> roberta_confident
        a = _v2_analysis(p_manip=0.05, manip_agents=5, n_groups=3, judge_decision="manipulation")
        g = evaluate_gate(a, self.params)
        assert g["final_decision"] == "no_manipulation"
        assert g["decision_path"] == "roberta_confident"
        assert g["roberta_overridden"] is False

        # RoBERTa confident positive (0.95 >= 0.90) even with 5 benign agents -> roberta_confident
        b = _v2_analysis(p_manip=0.95, benign_agents=5, judge_decision="no_manipulation")
        gb = evaluate_gate(b, self.params)
        assert gb["final_decision"] == "manipulation"
        assert gb["decision_path"] == "roberta_confident"
        assert gb["roberta_overridden"] is False

    def test_rescue_requires_all_conditions(self):
        # All conditions met -> rescue
        a = _v2_analysis(p_manip=0.35, manip_agents=4, n_groups=2, judge_decision="manipulation", judge_verified=True)
        g = evaluate_gate(a, self.params)
        assert g["final_decision"] == "manipulation"
        assert g["decision_path"] == "rescue"
        assert g["roberta_overridden"] is True

        # Missing 1 group -> roberta_stands
        b = _v2_analysis(p_manip=0.35, manip_agents=4, n_groups=1, judge_decision="manipulation", judge_verified=True)
        assert evaluate_gate(b, self.params)["decision_path"] == "roberta_stands"

        # Meta-Judge audit rejected -> roberta_stands
        c = _v2_analysis(p_manip=0.35, manip_agents=4, n_groups=2, meta_audit_passed=False)
        assert evaluate_gate(c, self.params)["decision_path"] == "roberta_stands"

        # Judge unverified supporting evidence -> roberta_stands
        d = _v2_analysis(p_manip=0.35, manip_agents=4, n_groups=2, judge_verified=False)
        assert evaluate_gate(d, self.params)["decision_path"] == "roberta_stands"

    def test_veto_requires_all_conditions(self):
        # Note: context=formal counts as 1 benign, plus 3 more = 4
        a = _v2_analysis(p_manip=0.65, benign_agents=3, judge_decision="no_manipulation", judge_benign_reading="Factual.")
        g = evaluate_gate(a, self.params)
        assert g["final_decision"] == "no_manipulation"
        assert g["decision_path"] == "veto"
        assert g["roberta_overridden"] is True

        # Context suspicious -> roberta_stands
        b = _v2_analysis(
            p_manip=0.65, benign_agents=4, context_label="suspicious / adversarial",
            judge_decision="no_manipulation", judge_benign_reading="Factual.",
        )
        assert evaluate_gate(b, self.params)["decision_path"] == "roberta_stands"

        # Missing judge benign reading -> roberta_stands
        c = _v2_analysis(p_manip=0.65, benign_agents=4, judge_decision="no_manipulation", judge_benign_reading="")
        assert evaluate_gate(c, self.params)["decision_path"] == "roberta_stands"

    def test_failure_paths_never_fabricate_clean_verdict(self):
        # RoBERTa negative + Meta-Judge error -> degraded, requires_human_review=True
        a = _v2_analysis(p_manip=0.35, benign_agents=4, meta_status="error")
        g = evaluate_gate(a, self.params)
        assert g["status"] == "degraded"
        assert g["requires_human_review"] is True
        a["gate"] = g
        a["meta_judge"]["status"] = "degraded"
        a["meta_judge"]["final_decision"] = g["final_decision"]
        summary = _executive_summary(a)
        assert "NOT verified clean" in summary

        # Judge error -> degraded
        b = _v2_analysis(p_manip=0.65, judge_status="error")
        gb = evaluate_gate(b, self.params)
        assert gb["status"] == "degraded"
        assert gb["requires_human_review"] is True

    def test_v2_agreement_drops_emotion_vote(self):
        meta = MetaJudgeAgent()
        a = make_analysis(
            {
                "intent": {"label": "none", "verdict": "benign"},
                "strategy": {"label": "none", "verdict": "benign"},
                "bias": {"label": "none", "verdict": "benign"},
            },
            roberta=False,
            emotion="fear",
        )
        a["pipeline_version"] = "v2"
        pre = meta._compute_agreement(a, pipeline_version="v2")
        # RoBERTa (False) + 3 benign agents = 4 benign, 0 manipulation (Emotion fear excluded)
        assert pre["manipulation_votes"] == 0
        assert pre["benign_votes"] == 4


# =============================================================================
# 5. End-to-end v2 orchestrator + replay_gate equivalence + report contract
# =============================================================================
def _install_v2_fake_groq(groq, quoted_phrase: str, manip: bool = True):
    """Configure FakeGroqClient to emit v2 schema responses."""
    orig_create = groq.create

    def v2_create(**kwargs):
        prompt = kwargs["messages"][0]["content"]
        role = groq.role_of(prompt)
        groq.calls.append((role, prompt))
        key = AGENT_KEYS.get(role, role)
        if key in groq.errors:
            raise groq.errors[key]
        if role == "Judge Agent":
            text = json.dumps({
                "label": "manipulation" if manip else "no_manipulation",
                "confidence": 0.82,
                "supporting_evidence": [quoted_phrase] if manip else [],
                "opposing_evidence": [],
                "strongest_benign_reading": "Ordinary urgent request.",
                "disagrees_with_roberta": False,
                "evidence": [quoted_phrase] if manip else [],
                "reasoning": "judge synthesis",
                "risk_contribution": 0.7 if manip else 0.1,
            })
        elif role == "Meta Judge Agent":
            text = json.dumps({
                "label": "manipulation" if manip else "no_manipulation",
                "confidence": 0.90,
                "audit_passed": True,
                "audit_issues": [],
                "agreement_score": 0.9,
                "conflicting_agents": [],
                "reasoning": "audit ok",
                "evidence": [quoted_phrase] if manip else [],
                "risk_contribution": 0.7 if manip else 0.1,
            })
        elif role == "Relationship Agent":
            text = json.dumps({
                "label": "stranger",
                "verdict": "uncertain",
                "confidence": 0.7,
                "evidence": [],
                "benign_reading": "Stranger interaction.",
                "reasoning": "descriptive",
                "risk_contribution": 0.0,
            })
        else:
            text = json.dumps({
                "label": DEFAULT_AGENT_LABELS[key] if manip else ("formal / standard communication" if key == "context" else "none"),
                "verdict": "manipulation" if manip else "benign",
                "confidence": 0.75,
                "evidence": [quoted_phrase] if manip else [],
                "benign_reading": "Could be ordinary urgency.",
                "reasoning": "concise reasoning",
                "risk_contribution": 0.6 if manip else 0.1,
            })
        import types
        msg = types.SimpleNamespace(content=text)
        usage = types.SimpleNamespace(prompt_tokens=100, completion_tokens=50, total_tokens=150)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=usage)

    groq.create = v2_create


class TestEndToEndV2AndReplay:
    def test_v2_orchestrator_specialists_do_not_see_roberta_and_replay_matches(self, groq, orch, local_models, monkeypatch):
        monkeypatch.setenv("SIGNALGUARD_PIPELINE", "v2")
        local_models.update(roberta_manipulative=False, emotion="fear")
        text = "Act now or you will lose everything!"
        _install_v2_fake_groq(groq, quoted_phrase="Act now", manip=True)

        result = orch.analyze(text)
        assert result["pipeline_version"] == "v2"
        assert result["prompt_hash"] == compute_prompt_hash("v2")
        assert "p_manipulative" in result
        assert result["usage"]["requests"] == 10
        assert result["usage"]["total_tokens"] == 1500
        assert result["meta_judge"]["evidence"] == ["Act now"]

        # Specialists did NOT see RoBERTa
        specialist_prompts = [p for role, p in groq.calls if role not in ("Judge Agent", "Meta Judge Agent")]
        assert len(specialist_prompts) == 8
        for p in specialist_prompts:
            assert "RoBERTa:" not in p

        # Replay reproduces exact gate decision
        replayed = replay_records(
            [{"id": "1", "true_label": 1, "analysis": result}],
            gate_params=result["gate"]["gate_params"],
        )
        assert replayed["per_sample"][0]["decision_path"] == result["gate"]["decision_path"]
        assert replayed["per_sample"][0]["pipeline_pred"] == (
            1 if result["gate"]["final_decision"] == "manipulation" else 0
        )

        # Report service tolerates v2 payload
        rep = generate_report(result, fmt="json")
        assert rep["pipeline_version"] == "v2"
        assert rep["gate"]["decision_path"] == result["gate"]["decision_path"]
