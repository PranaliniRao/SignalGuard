"""
Isolated test for the Intent Agent only.
Runs RoBERTa + Emotion first to build context, then fires the Intent Agent.
Does NOT run the remaining 7 agents.
"""

import time
from services.roberta_service import predict_manipulation
from services.emotion_service import predict_emotion
from orchestrator import _build_intent_prompt, _run_intent_agent, _call_qwen_text

TESTS = [
    "If you truly loved me, you would do this for me without question.",
    "Your account will be permanently deleted in 24 hours unless you act now.",
    "Everyone else has already donated. Don't be the only one who doesn't care.",
]

if __name__ == "__main__":
    print("\n########## INTENT AGENT — ISOLATED TEST ##########\n")

    for i, text in enumerate(TESTS, 1):
        print(f"\n{'='*50}")
        print(f"TEST {i}: {text}")
        print(f"{'='*50}\n")

        # Build context from services
        roberta = predict_manipulation(text)
        emotion  = predict_emotion(text)

        analysis = {
            "text_analyzed": text,
            "roberta_output": roberta,
            "emotion_output": emotion,
            "vision_output":  None,
        }

        # Run Intent Agent
        t = time.perf_counter()
        result = _run_intent_agent(analysis)
        total = time.perf_counter() - t

        print("RETURNED DICT:")
        print(f"  agent_name      : {result.get('agent_name')}")
        print(f"  label           : {result.get('label')}")
        print(f"  confidence      : {result.get('confidence', 0.0) * 100:.1f}%")
        print(f"  risk_contribution: {result.get('risk_contribution', 0.0)}")
        print(f"  reasoning       : {str(result.get('reasoning', ''))[:120]}...")
        print(f"  evidence        : {result.get('evidence', [])}")
        print(f"  total time      : {total:.2f}s")

    print("\n########## INTENT AGENT TEST COMPLETE ##########\n")
