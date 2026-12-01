"""
Configuration — loads environment variables and provides centralized config.
"""

import os
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

# API Keys
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

# Vision Service (Qwen) — update on every Colab restart
QWEN_API_URL = "https://doorbell-veto-neurotic.ngrok-free.dev/analyze-image"


# Model paths
ROBERTA_MODEL_PATH = "ai_models/roberta"
EMOTION_MODEL_PATH = "ai_models/emotion"

# LLM Model
LLM_MODEL_NAME = "llama-3.3-70b-versatile"

# Experimental v2 evidence-gated pipeline settings (all default to legacy behaviour)
DEFAULT_GATE_PARAMS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "config", "gate_params.json"
)


def _env_bool(name: str, default: bool) -> bool:
    val = os.getenv(name)
    if val is None or not val.strip():
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def get_pipeline_version() -> str:
    """Return 'legacy' (default) or 'v2' from SIGNALGUARD_PIPELINE."""
    val = os.getenv("SIGNALGUARD_PIPELINE", "legacy").strip().lower()
    if val not in ("legacy", "v2"):
        raise ValueError(f"Invalid SIGNALGUARD_PIPELINE={val!r}; expected 'legacy' or 'v2'.")
    return val


def specialists_see_roberta(pipeline_version: str | None = None) -> bool:
    """In legacy, specialists see RoBERTa; in v2, default False unless overridden."""
    pv = pipeline_version or get_pipeline_version()
    default = pv != "v2"
    return _env_bool("SPECIALISTS_SEE_ROBERTA", default)


def skip_agents_outside_band() -> bool:
    """Optional quota-saving flag: skip LLM agents when RoBERTa is outside (lo, hi)."""
    return _env_bool("SKIP_AGENTS_OUTSIDE_BAND", False)


def get_llm_temperature() -> float:
    """Return LLM temperature from LLM_TEMPERATURE env var (default 0.2)."""
    raw = os.getenv("LLM_TEMPERATURE", "0.2").strip()
    try:
        return float(raw)
    except ValueError:
        return 0.2
