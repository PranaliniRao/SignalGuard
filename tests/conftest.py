"""
Shared fixtures for the reliability test-suite.

Everything external is faked - NO network, NO Groq, NO model weights:
  * RoBERTa / emotion / vision services are replaced by tiny stubs.
  * The Groq SDK client inside services.llm_service is replaced by FakeGroqClient,
    so the REAL call_llm / error-sanitising code path is exercised.
"""
import json
import os
import re
import sys
import types

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# --- stub the heavy local-model services BEFORE orchestrator is imported -------------
STATE = {"roberta_manipulative": True, "emotion": "fear"}


def _predict_manipulation(text):
    m = STATE["roberta_manipulative"]
    return {
        "label": "manipulative" if m else "non_manipulative",
        "is_manipulative": m,
        "confidence": 0.93,
        "probabilities": {"manipulative": 0.93 if m else 0.07, "non_manipulative": 0.07 if m else 0.93},
    }


def _predict_emotion(text):
    primary = STATE["emotion"]
    allem = {k: 0.0 for k in ("joy", "sadness", "anger", "fear", "surprise", "disgust", "neutral")}
    allem[primary] = 0.9
    return {"primary_emotion": primary, "confidence": 0.9, "all_emotions": allem}


for _name, _attrs in (
    ("services.roberta_service", {"predict_manipulation": _predict_manipulation}),
    ("services.emotion_service", {"predict_emotion": _predict_emotion}),
):
    _mod = types.ModuleType(_name)
    _mod.__dict__.update(_attrs)
    sys.modules[_name] = _mod

# A raw provider error exactly as it might surface - full of things users must never see.
RAW_SECRET = "gsk_LIVEKEY1234567890"
RAW_PROVIDER_ERROR = (
    "Error code: 429 - {'error': {'message': 'Rate limit reached for model `openai/gpt-oss-120b` in "
    "organization `org_01hxyz` service tier `on_demand` on tokens per minute (TPM): Limit 8000, Used 7900. "
    f"Authorization: Bearer {RAW_SECRET}', 'type': 'tokens', 'code': 'rate_limit_exceeded'}}}}"
)
LEAK_MARKERS = ("gsk_", "org_01hxyz", "Rate limit", "rate_limit", "tokens per minute", "Bearer",
                "openai/gpt-oss", "Error code", "GROQ_API_KEY", "Groq")

AGENT_KEYS = {
    "Intent Agent": "intent", "Vulnerability Agent": "vulnerability",
    "Emotion Exploitation Agent": "emotion_exploitation", "Strategy Agent": "strategy",
    "Context Agent": "context", "Motive Agent": "motive", "Bias Agent": "bias",
    "Relationship Agent": "relationship",
}
DEFAULT_AGENT_LABELS = {
    "intent": "fear induction", "vulnerability": "fear", "emotion_exploitation": "fear",
    "strategy": "urgency tactics", "context": "suspicious / adversarial", "motive": "money",
    "bias": "scarcity bias", "relationship": "stranger",
}
BENIGN_AGENT_LABELS = {
    "intent": "none", "vulnerability": "none", "emotion_exploitation": "none",
    "strategy": "none", "context": "formal / standard communication", "motive": "none",
    "bias": "none", "relationship": "peer / friend",
}


class FakeAPIError(Exception):
    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class _Completions:
    def __init__(self, owner):
        self.owner = owner

    def create(self, **kwargs):
        return self.owner.create(**kwargs)


class FakeGroqClient:
    """Stands in for groq.Groq. Behaviour is configured per role (agent / judge / meta)."""

    def __init__(self):
        self.agent_labels = dict(DEFAULT_AGENT_LABELS)
        self.judge_label = "manipulation"
        self.meta_label = "manipulation"
        self.errors = {}        # role -> Exception to raise
        self.raw = {}           # role -> raw text to return instead of valid JSON
        self.calls = []         # (role, prompt)
        self.chat = types.SimpleNamespace(completions=_Completions(self))

    @staticmethod
    def role_of(prompt):
        m = re.search(r"You are the (.+?) in a psychological", prompt)
        return m.group(1) if m else "unknown"

    def create(self, **kwargs):
        prompt = kwargs["messages"][0]["content"]
        role = self.role_of(prompt)
        self.calls.append((role, prompt))
        key = AGENT_KEYS.get(role, role)
        if key in self.errors:
            raise self.errors[key]
        if key in self.raw:
            text = self.raw[key]
        elif role == "Judge Agent":
            text = json.dumps({"label": self.judge_label, "confidence": 0.82, "reasoning": "judge reasoning",
                               "evidence": ["j"], "risk_contribution": 0.7})
        elif role == "Meta Judge Agent":
            text = json.dumps({"label": self.meta_label, "confidence": 0.91, "agreement_score": 0.99,
                               "conflicting_agents": ["llm-made-up"], "reasoning": "meta reasoning",
                               "evidence": ["m"], "risk_contribution": 0.8})
        else:
            text = json.dumps({"label": self.agent_labels[key], "confidence": 0.7, "reasoning": f"{key} reasoning",
                               "evidence": ["e"], "risk_contribution": 0.5})
        message = types.SimpleNamespace(content=text)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])


@pytest.fixture
def groq(monkeypatch):
    """Install a FakeGroqClient into the real llm_service (so call_llm itself is exercised)."""
    from services import llm_service
    client = FakeGroqClient()
    monkeypatch.setattr(llm_service, "_client", client)
    return client


@pytest.fixture
def local_models():
    """Control the stubbed RoBERTa / emotion outputs."""
    STATE.update(roberta_manipulative=True, emotion="fear")
    yield STATE
    STATE.update(roberta_manipulative=True, emotion="fear")


@pytest.fixture
def orch():
    import orchestrator
    return orchestrator


def make_analysis(agents, *, roberta=True, emotion="fear", judge=None):
    """Build a shared-analysis dict directly (for Meta-Judge / report unit tests)."""
    return {
        "input_type": "text", "text_analyzed": "some text",
        "roberta_output": {"label": "manipulative" if roberta else "non_manipulative",
                           "is_manipulative": roberta, "confidence": 0.9},
        "emotion_output": {"primary_emotion": emotion, "confidence": 0.9, "all_emotions": {emotion: 0.9}},
        "agents": {k: {"agent_name": k, "label": v, "confidence": 0.7, "reasoning": "r", "evidence": [],
                       "risk_contribution": 0.5} if not isinstance(v, dict) else v
                   for k, v in agents.items()},
        "judge": judge if judge is not None else {"decision": "inconclusive", "status": "error",
                                                   "confidence": 0.0, "reasoning": "", "evidence": []},
    }


def failed_agent(name="Agent"):
    return {"agent_name": name, "available": False, "status": "error", "error": "unavailable",
            "label": "error", "verdict": None, "confidence": 0.0, "reasoning": "Analysis unavailable: x",
            "evidence": [], "risk_contribution": 0.0}
