"""
Focused unit tests for the six reliability / reporting fixes + text and image regressions.
Offline: Groq, RoBERTa, emotion and Qwen are all faked (see conftest.py).
"""
import json

import pytest

from conftest import (
    BENIGN_AGENT_LABELS, LEAK_MARKERS, RAW_PROVIDER_ERROR, RAW_SECRET,
    FakeAPIError, failed_agent, make_analysis,
)
from agents.metajudge import MetaJudgeAgent
from agents.verdicts import (
    MIN_VALID_AGENT_VERDICTS, agent_verdict, build_integrity, is_manipulation_finding, normalize_verdict,
)
from services import llm_service
from services.report_service import _executive_summary, generate_report


def assert_no_leak(blob: str):
    for marker in LEAK_MARKERS:
        assert marker not in blob, f"provider detail leaked: {marker!r}"


def all_roles_fail(groq, exc):
    groq.errors = {k: exc for k in (
        "intent", "vulnerability", "emotion_exploitation", "strategy", "context", "motive", "bias",
        "relationship", "Judge Agent", "Meta Judge Agent")}


# =============================================================================
# 1. Provider error leakage
# =============================================================================
class TestProviderErrorLeakage:
    PROMPT = "System Instruction:\nYou are the Intent Agent in a psychological manipulation detection system."

    def test_call_llm_error_is_safe_and_detail_is_redacted(self, groq):
        groq.errors = {"intent": FakeAPIError(RAW_PROVIDER_ERROR, 429)}
        with pytest.raises(llm_service.LLMServiceError) as exc:
            llm_service.call_llm(self.PROMPT)
        assert str(exc.value) == llm_service.PUBLIC_BUSY
        assert_no_leak(str(exc.value) + exc.value.public_message)
        assert RAW_SECRET not in exc.value.detail            # key redacted even in the log detail
        assert "[REDACTED]" in exc.value.detail

    @pytest.mark.parametrize("status,expected", [
        (429, llm_service.PUBLIC_BUSY),
        (401, llm_service.PUBLIC_NOT_CONFIGURED),
        (403, llm_service.PUBLIC_NOT_CONFIGURED),
        (500, llm_service.PUBLIC_UNAVAILABLE),
        (None, llm_service.PUBLIC_UNAVAILABLE),
    ])
    def test_error_classes_map_to_friendly_messages(self, groq, status, expected):
        groq.errors = {"intent": FakeAPIError(RAW_PROVIDER_ERROR, status)}
        with pytest.raises(llm_service.LLMServiceError) as exc:
            llm_service.call_llm(self.PROMPT)
        assert exc.value.public_message == expected

    def test_missing_api_key_message_does_not_reveal_configuration(self, monkeypatch):
        monkeypatch.setattr(llm_service, "_client", None)
        monkeypatch.delenv("GROQ_API_KEY", raising=False)
        with pytest.raises(llm_service.LLMServiceError) as exc:
            llm_service.call_llm("hello")
        assert str(exc.value) == llm_service.PUBLIC_NOT_CONFIGURED
        assert "GROQ_API_KEY" not in str(exc.value)

    def test_redact_strips_keys_and_tokens(self):
        text = llm_service.redact(f"key {RAW_SECRET} Authorization: Bearer abc.def api_key=zzz")
        assert RAW_SECRET not in text and "abc.def" not in text and "zzz" not in text

    def test_full_pipeline_provider_failure_never_reaches_report_or_payload(self, groq, orch, local_models, capsys):
        all_roles_fail(groq, FakeAPIError(RAW_PROVIDER_ERROR, 429))
        result = orch.analyze("Act now or lose everything.")
        generate_report(result, fmt="console")
        blob = json.dumps(result, default=str)
        blob += json.dumps(generate_report(result, fmt="json"), default=str)
        blob += generate_report(result, fmt="console")
        assert_no_leak(blob)
        # technical detail is still available in the BACKEND log (redacted)
        logs = capsys.readouterr().out
        assert "Rate limit" in logs
        assert RAW_SECRET not in logs
        assert result["judge"]["decision"] == "inconclusive"
        assert result["meta_judge"]["final_decision"] == "inconclusive"
        assert result["judge"]["error"] == llm_service.PUBLIC_BUSY

    def test_unparsable_model_output_is_not_echoed(self, groq, orch, local_models):
        groq.raw = {"intent": f"definitely not json {RAW_SECRET} org_01hxyz"}
        result = orch.analyze("text")
        intent = result["agents"]["intent"]
        assert intent["available"] is False
        assert_no_leak(json.dumps(result, default=str))
        assert intent["reasoning"].startswith("Analysis unavailable")

    def test_flask_hides_unexpected_exception_text(self, monkeypatch):
        import app as flask_app
        monkeypatch.setattr(flask_app, "analyze", lambda value: (_ for _ in ()).throw(RuntimeError(RAW_PROVIDER_ERROR)))
        resp = flask_app.app.test_client().post("/analyze", json={"text": "hello"})
        assert resp.status_code == 500
        assert_no_leak(resp.get_data(as_text=True))
        assert resp.get_json()["error"] == llm_service.PUBLIC_STEP_FAILED

    def test_flask_end_to_end_with_provider_down_returns_safe_payload(self, groq, local_models):
        import app as flask_app
        all_roles_fail(groq, FakeAPIError(RAW_PROVIDER_ERROR, 429))
        resp = flask_app.app.test_client().post("/analyze", json={"text": "Act now or lose everything."})
        assert resp.status_code == 200
        assert_no_leak(resp.get_data(as_text=True))


# =============================================================================
# 2. Failed agents excluded from highlights
# =============================================================================
class TestFailedAgentsExcluded:
    def run_with_failures(self, groq, orch, local_models, failed=("intent", "strategy")):
        groq.errors = {k: FakeAPIError(RAW_PROVIDER_ERROR, 500) for k in failed}
        return orch.analyze("Act now or lose everything.")

    def test_failed_agents_are_explicitly_unavailable(self, groq, orch, local_models):
        r = self.run_with_failures(groq, orch, local_models)
        for key in ("intent", "strategy"):
            a = r["agents"][key]
            assert a["available"] is False and a["status"] == "error" and a["label"] == "error"
            assert a["verdict"] is None and a["risk_contribution"] == 0.0 and a["evidence"] == []
            assert a["error"] == llm_service.PUBLIC_UNAVAILABLE
        assert r["agents"]["vulnerability"]["available"] is True
        assert r["integrity"]["unavailable_agents"] == ["intent", "strategy"]
        assert r["integrity"]["status"] == "partial"

    def test_report_highlights_only_reflect_valid_outputs(self, groq, orch, local_models):
        r = self.run_with_failures(groq, orch, local_models)
        summary = _executive_summary(r)
        technique_line = next(l for l in summary.splitlines() if l.startswith("Primary techniques detected"))
        assert "(intent)" not in technique_line and "(strategy)" not in technique_line
        assert "error" not in technique_line.lower()
        assert "Unavailable agent analysis (2 of 8): intent, strategy" in summary
        console = generate_report(r, fmt="console")
        assert console.count("UNAVAILABLE") == 2
        exported = generate_report(r, fmt="json")["agents"]
        assert exported["intent"]["available"] is False and exported["intent"]["verdict"] is None
        assert exported["vulnerability"]["available"] is True

    def test_error_labelled_agent_is_never_a_finding(self):
        assert not is_manipulation_finding("intent", failed_agent())
        assert not is_manipulation_finding("intent", {"label": "error"})
        assert not is_manipulation_finding("intent", {"label": "fear induction", "status": "error"})
        assert not is_manipulation_finding("intent", {"label": "fear induction", "error": "x"})
        assert is_manipulation_finding("intent", {"label": "fear induction"})


# =============================================================================
# 3. Primary techniques
# =============================================================================
class TestPrimaryTechniques:
    @staticmethod
    def analysis_with(agents, decision="manipulation"):
        a = make_analysis(agents)
        a["judge"] = {"decision": decision, "confidence": 0.8, "reasoning": "j", "evidence": []}
        a["meta_judge"] = {"final_decision": decision, "confidence": 0.9, "reasoning": "m", "conflicting_agents": []}
        return a

    @pytest.mark.parametrize("benign", ["none", "no_manipulation", "neutral", "benign", "unknown", "error",
                                         "Non-Manipulative", "sarcasm", "genuine concern", "NONE."])
    def test_benign_labels_never_listed_as_techniques(self, benign):
        a = self.analysis_with({"strategy": "gaslighting", "intent": benign, "bias": benign, "motive": benign,
                                "context": benign, "relationship": "stranger"})
        summary = _executive_summary(a)
        line = next(l for l in summary.splitlines() if l.startswith("Primary techniques detected"))
        assert line == "Primary techniques detected: gaslighting (strategy)."

    def test_relationship_labels_are_not_techniques(self):
        a = self.analysis_with({"strategy": "none", "relationship": "authority figure"})
        assert "Primary techniques" not in _executive_summary(a)

    def test_benign_result_has_no_techniques_line(self):
        a = self.analysis_with({k: v for k, v in BENIGN_AGENT_LABELS.items()}, decision="no_manipulation")
        summary = _executive_summary(a)
        assert "NON-MANIPULATIVE" in summary and "Primary techniques" not in summary
        assert "Targeted vulnerability" not in summary

    def test_isolated_signal_not_described_as_technique_when_decision_is_clean(self):
        a = self.analysis_with({"strategy": "urgency tactics", "intent": "none"}, decision="no_manipulation")
        summary = _executive_summary(a)
        assert "Primary techniques detected" not in summary
        assert "Agent signals not upheld by the final decision: urgency tactics (strategy)." in summary


# =============================================================================
# 4. Agreement calculation
# =============================================================================
class TestAgreement:
    meta = MetaJudgeAgent()

    def test_equivalent_verdicts_are_normalised(self):
        for label in ("none", "None", "no_manipulation", "No Manipulation", "NO-MANIPULATION", "Non-Manipulative",
                      "non_manipulative", "benign", "Neutral", "sarcasm", "formal / standard communication"):
            assert normalize_verdict(label) == "benign", label
        for label in ("Fear Induction", "fear_induction", "fear-induction", "FOMO", "manipulation",
                      "Manipulative", "suspicious / adversarial", "Urgency Tactics"):
            assert normalize_verdict(label) == "manipulation", label
        for label in ("", None, "error", "Unknown", "unavailable", "totally new label"):
            assert normalize_verdict(label) is None, label

    def test_relationship_agent_is_descriptive_and_never_votes(self):
        for label in ("stranger", "romantic partner", "authority figure", "peer / friend", "unknown"):
            assert agent_verdict("relationship", {"label": label}) is None
        # Even a label that would be a verdict for any other agent must not vote for Relationship.
        for label in ("none", "no_manipulation", "fear", "manipulation"):
            assert agent_verdict("relationship", {"label": label}) is None
            assert agent_verdict("intent", {"label": label}) is not None
        a = make_analysis({k: "none" for k in ("intent", "vulnerability", "strategy", "bias")} | {"relationship": "stranger"},
                          roberta=False, emotion="neutral")
        r = self.meta._compute_agreement(a, False)
        assert "relationship" not in r["conflicting_agents"] and r["valid_agents"] == 4
        # same for a manipulative conversation: relationship must not show up as a conflict
        a = make_analysis({"intent": "fear induction", "vulnerability": "fear", "strategy": "urgency tactics",
                           "relationship": "peer / friend"})
        assert "relationship" not in self.meta._compute_agreement(a, True)["conflicting_agents"]

    def test_benign_labels_are_not_counted_as_conflicts(self):
        agents = {"intent": "none", "vulnerability": "no_manipulation", "emotion_exploitation": "None",
                  "strategy": "Non-Manipulative", "context": "sarcasm", "motive": "none", "bias": "none",
                  "relationship": "stranger"}
        a = make_analysis(agents, roberta=False, emotion="neutral",
                          judge={"decision": "no_manipulation", "confidence": 0.9})
        r = self.meta._compute_agreement(a, False)
        assert r["agreement_score"] == 1.0 and r["conflicting_agents"] == []
        assert r["valid_agents"] == 7 and not r["insufficient"]

    def test_failed_agents_are_excluded_from_agreement(self):
        agents = {"intent": "fear induction", "vulnerability": "fear", "emotion_exploitation": "fear",
                  "strategy": "urgency tactics", "context": "suspicious / adversarial",
                  "motive": failed_agent(), "bias": failed_agent(), "relationship": failed_agent()}
        r = self.meta._compute_agreement(make_analysis(agents), True)
        assert r["valid_agents"] == 5
        assert r["agreement_score"] == 1.0 and r["conflicting_agents"] == []   # failures are no "benign votes"

    def test_mixed_verdicts_give_exact_score_and_conflicts(self):
        agents = {"intent": "fear induction", "vulnerability": "fear", "emotion_exploitation": "fear",
                  "strategy": "urgency tactics", "context": "formal / standard communication", "motive": "none",
                  "bias": failed_agent(), "relationship": "stranger"}
        r = self.meta._compute_agreement(make_analysis(agents), True)   # RoBERTa+Emotion+4 manip, 2 benign
        assert r["valid_signals"] == 8 and r["agreement_score"] == 0.75
        assert r["conflicting_agents"] == ["context", "motive"]
        assert (r["manipulation_votes"], r["benign_votes"]) == (6, 2)

    def test_insufficient_valid_agents_are_handled_safely(self):
        agents = {"intent": "fear induction", "vulnerability": "fear", "strategy": failed_agent(),
                  "bias": failed_agent(), "context": failed_agent()}
        r = self.meta._compute_agreement(make_analysis(agents), True)
        assert MIN_VALID_AGENT_VERDICTS == 3 and r["valid_agents"] == 2
        assert r["insufficient"] is True and r["agreement_score"] == 0.0 and r["conflicting_agents"] == []
        assert self.meta._compute_agreement({"agents": {}}, True)["insufficient"] is True   # no data at all

    def test_reported_agreement_is_deterministic_not_the_llms_guess(self, groq):
        a = make_analysis({k: "fear" if k != "context" else "suspicious / adversarial" for k in
                           ("intent", "vulnerability", "emotion_exploitation", "strategy", "context", "motive", "bias")})
        result = self.meta.analyze(a)         # fake LLM claims agreement 0.99 and a made-up conflict
        assert result["agreement_score"] == 1.0
        assert "llm-made-up" not in result["conflicting_agents"]
        assert result["agreement_insufficient"] is False

    def test_insufficient_agents_flag_the_final_result(self, groq):
        a = make_analysis({"intent": "fear induction", "vulnerability": "fear", "strategy": failed_agent()})
        result = self.meta.analyze(a)
        assert result["agreement_insufficient"] is True and result["requires_human_review"] is True
        assert result["agreement_score"] == 0.0 and "unavailable" in result["final_summary"]


# =============================================================================
# 5. Degraded / unverified warnings (backend contract used by LiveAnalysisResults)
# =============================================================================
class TestDegradedWarnings:
    def test_integrity_statuses(self, groq, orch, local_models):
        complete = orch.analyze("text")
        assert complete["integrity"] == {"status": "complete", "warnings": [], "requires_human_review": False,
                                         "unavailable_agents": [], "valid_agent_verdicts": 7}
        groq.errors = {"bias": FakeAPIError("x", 500)}
        assert orch.analyze("text")["integrity"]["status"] == "partial"
        groq.errors = {"Meta Judge Agent": FakeAPIError("x", 500)}
        degraded = orch.analyze("text")
        assert degraded["meta_judge"]["status"] == "degraded"
        assert degraded["integrity"]["status"] == "degraded" and degraded["integrity"]["requires_human_review"]
        all_roles_fail(groq, FakeAPIError("x", 500))
        inconclusive = orch.analyze("text")
        assert inconclusive["integrity"]["status"] == "inconclusive"
        assert inconclusive["integrity"]["requires_human_review"] is True

    def test_warnings_flow_to_json_export_report_and_api(self, groq, orch, local_models):
        groq.errors = {"Meta Judge Agent": FakeAPIError("x", 500), "bias": FakeAPIError("x", 500)}
        r = orch.analyze("text")
        assert generate_report(r, fmt="json")["integrity"] == r["integrity"]
        console = generate_report(r, fmt="console")
        assert "ANALYSIS INTEGRITY" in console and "Human review required" in console
        assert any("unverified" in w.lower() for w in r["integrity"]["warnings"])
        assert any("unavailable" in w.lower() for w in r["integrity"]["warnings"])
        import app as flask_app
        body = flask_app.app.test_client().post("/analyze", json={"text": "text"}).get_json()
        assert body["analysis"]["integrity"]["status"] == "degraded"

    def test_build_integrity_works_on_legacy_payloads_without_the_key(self):
        legacy = make_analysis({"intent": "fear induction"})
        legacy["meta_judge"] = {"final_decision": "manipulation", "status": "degraded", "fallback": "judge"}
        assert build_integrity(legacy)["status"] == "degraded"


# =============================================================================
# 6. Fallback tie handling
# =============================================================================
def fallback_analysis(manip_agents, benign_agents, *, roberta, emotion, judge=None):
    agents = {}
    keys = ["intent", "vulnerability", "emotion_exploitation", "strategy", "motive", "bias"]
    for i in range(manip_agents):
        agents[keys[i]] = "fear induction" if keys[i] == "intent" else "fear"
    for j in range(benign_agents):
        agents[keys[manip_agents + j]] = "none"
    return make_analysis(agents, roberta=roberta, emotion=emotion, judge=judge)


class TestFallbackTies:
    meta = MetaJudgeAgent()

    def test_clear_manipulation_majority_still_falls_back_to_manipulation(self):
        a = fallback_analysis(5, 0, roberta=True, emotion="fear")          # 7 vs 0
        r = self.meta.failure_result(a, "service busy")
        assert r["final_decision"] == "manipulation" and r["status"] == "degraded"
        assert r["fallback"] == "majority_vote" and r["requires_human_review"] is True
        assert r["confidence"] == 0.0

    def test_clear_benign_majority_is_inconclusive_never_clean(self):
        a = fallback_analysis(0, 5, roberta=False, emotion="neutral")      # 0 vs 7
        r = self.meta.failure_result(a, "service busy")
        assert r["final_decision"] == "inconclusive" and r["status"] == "error"
        assert r["final_decision"] != "no_manipulation" and r["requires_human_review"] is True

    def test_exact_tie_is_inconclusive_and_requires_human_review(self):
        a = fallback_analysis(2, 2, roberta=True, emotion="neutral")       # RoBERTa+2 = 3 vs Emotion+2 = 3
        pre = self.meta._compute_agreement(a)
        assert (pre["manipulation_votes"], pre["benign_votes"], pre["majority"]) == (3, 3, "tie")
        assert pre["majority_manipulative"] is False       # a tie is NOT a manipulation majority
        r = self.meta.failure_result(a, "service busy")
        assert r["final_decision"] == "inconclusive" and r["status"] == "error"
        assert r["fallback"] == "tie" and r["requires_human_review"] is True
        assert "exact tie" in r["reasoning"] and r["agreement_score"] == 0.5
        assert r["final_decision"] not in ("manipulation", "no_manipulation")

    def test_tie_with_a_genuine_judge_positive_preserves_that_finding(self):
        a = fallback_analysis(2, 2, roberta=True, emotion="neutral",
                              judge={"decision": "manipulation", "confidence": 0.8})
        r = self.meta.failure_result(a, "service busy")                  # judge adds a vote: 4 vs 3 -> clear majority
        assert r["final_decision"] == "manipulation" and r["status"] == "degraded"
        b = fallback_analysis(2, 3, roberta=True, emotion="neutral",
                              judge={"decision": "manipulation", "confidence": 0.8})   # 4 vs 4 tie, judge positive
        pre = self.meta._compute_agreement(b)
        assert pre["majority"] == "tie"
        rb = self.meta.failure_result(b, "service busy")
        assert rb["final_decision"] == "manipulation" and rb["fallback"] == "judge"

    def test_too_few_valid_agents_is_inconclusive_even_with_a_manipulation_majority(self):
        a = fallback_analysis(2, 0, roberta=True, emotion="fear")          # only 2 valid agents
        r = self.meta.failure_result(a, "service busy")
        assert r["final_decision"] == "inconclusive" and r["agreement_insufficient"] is True

    def test_end_to_end_tie_through_the_orchestrator(self, groq, orch, local_models):
        local_models.update(roberta_manipulative=True, emotion="neutral")
        groq.agent_labels.update(intent="fear induction", vulnerability="none", strategy="urgency tactics", bias="none")
        groq.errors = {k: FakeAPIError("x", 500) for k in ("emotion_exploitation", "context", "motive",
                                                           "Judge Agent", "Meta Judge Agent")}
        r = orch.analyze("text")
        assert r["meta_judge"]["final_decision"] == "inconclusive"
        assert r["meta_judge"]["fallback"] == "tie" and r["meta_judge"]["requires_human_review"] is True
        assert r["integrity"]["status"] == "inconclusive" and r["integrity"]["requires_human_review"]
        assert any("exact tie" in w for w in r["integrity"]["warnings"])

    def test_end_to_end_clear_majorities_through_the_orchestrator(self, groq, orch, local_models):
        groq.errors = {"Judge Agent": FakeAPIError("x", 500), "Meta Judge Agent": FakeAPIError("x", 500)}
        manip = orch.analyze("text")["meta_judge"]
        assert manip["final_decision"] == "manipulation" and manip["fallback"] == "majority_vote"
        local_models.update(roberta_manipulative=False, emotion="neutral")
        groq.agent_labels.update(BENIGN_AGENT_LABELS)
        benign = orch.analyze("text")["meta_judge"]
        assert benign["final_decision"] == "inconclusive" and benign["final_decision"] != "no_manipulation"


# =============================================================================
# Regression: text-only and image pipelines (successful runs)
# =============================================================================
class TestRegression:
    def test_text_only_manipulative_pipeline(self, groq, orch, local_models):
        r = orch.analyze("Your account will be suspended tonight unless you verify now.")
        assert r["input_type"] == "text" and r["vision_output"] is None
        assert r["roberta_output"]["label"] == "manipulative"
        assert set(r["agents"]) == {"intent", "vulnerability", "emotion_exploitation", "strategy", "context",
                                    "motive", "bias", "relationship"}
        assert all(a["available"] for a in r["agents"].values())
        assert "status" not in r["judge"] and "status" not in r["meta_judge"]       # success dicts unchanged
        assert r["judge"]["decision"] == "manipulation" and r["meta_judge"]["final_decision"] == "manipulation"
        assert r["meta_judge"]["agreement_score"] == 1.0 and r["integrity"]["status"] == "complete"
        assert len(groq.calls) == 10                                                # 8 agents + judge + meta
        summary = _executive_summary(r)
        assert "MANIPULATIVE with 91.0% confidence" in summary and "Primary techniques detected" in summary

    def test_text_only_neutral_pipeline(self, groq, orch, local_models):
        local_models.update(roberta_manipulative=False, emotion="neutral")
        groq.agent_labels.update(BENIGN_AGENT_LABELS)
        groq.judge_label = groq.meta_label = "no_manipulation"
        r = orch.analyze("The quarterly financial report will be published next Monday.")
        assert r["meta_judge"]["final_decision"] == "no_manipulation"
        assert r["meta_judge"]["agreement_score"] == 1.0 and r["meta_judge"]["conflicting_agents"] == []
        assert r["integrity"]["status"] == "complete"
        summary = _executive_summary(r)
        assert "NON-MANIPULATIVE" in summary and "Primary techniques" not in summary

    def test_image_pipeline_passes_vision_output_downstream(self, groq, orch, local_models, monkeypatch):
        qwen = {"visual_facts": {"scene_description": "A red warning banner", "objects": ["banner"],
                                 "ocr_text": "ACT NOW OR LOSE EVERYTHING"},
                "psychological_observations": {"emotional_tone": ["fear"], "urgency_cues": ["countdown"],
                                               "fear_cues": ["red"], "visual_persuasion": ["banner"],
                                               "propaganda_elements": []}}
        monkeypatch.setattr(orch, "analyze_image", lambda path: qwen)
        r = orch.analyze("C:/tmp/example.png")
        assert r["input_type"] == "image" and r["vision_output"] == qwen
        assert r["text_analyzed"] == "ACT NOW OR LOSE EVERYTHING"
        assert any("Vision Analysis (Qwen)" in p and "countdown" in p for _, p in groq.calls)
        assert r["integrity"]["status"] == "complete" and r["meta_judge"]["final_decision"] == "manipulation"

    def test_image_pipeline_vision_failure_stays_a_safe_vision_error(self, orch, local_models, monkeypatch):
        from services.vision_service import VisionServiceError

        def boom(path):
            raise VisionServiceError(503, "Image analysis service is unavailable.", "ConnectionError internal detail")
        monkeypatch.setattr(orch, "analyze_image", boom)
        with pytest.raises(VisionServiceError) as exc:
            orch.analyze("C:/tmp/example.png")
        assert str(exc.value) == "Image analysis service is unavailable." and exc.value.status_code == 503

    def test_legacy_mode_snapshot_unchanged_and_preserves_meta_evidence(self, groq, orch, local_models):
        r = orch.analyze("Act now or lose everything.")
        assert r["pipeline_version"] == "legacy"
        assert r["meta_judge"]["final_decision"] == "manipulation"
        assert r["meta_judge"]["evidence"] == ["m"]
        assert "gate" not in r
