import os
import torch
from transformers import AutoTokenizer, AutoModelForSequenceClassification

MODEL_DIR = os.path.join(os.path.dirname(__file__), "..", "ai_models", "roberta")
DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")

_tokenizer = AutoTokenizer.from_pretrained(MODEL_DIR)
_model = AutoModelForSequenceClassification.from_pretrained(MODEL_DIR)
_model.to(DEVICE)
_model.eval()


def predict_manipulation(text: str) -> dict:
    inputs = _tokenizer(
        text,
        return_tensors="pt",
        truncation=True,
        padding=True,
        max_length=512
    )
    inputs = {k: v.to(DEVICE) for k, v in inputs.items()}

    with torch.no_grad():
        outputs = _model(**inputs)

    probs = torch.softmax(outputs.logits, dim=-1).squeeze()
    predicted_class = torch.argmax(probs).item()

    manipulative_prob = probs[1].item()
    non_manipulative_prob = probs[0].item()

    label = "manipulative" if predicted_class == 1 else "non_manipulative"

    return {
        "label": label,
        "is_manipulative": predicted_class == 1,
        "confidence": probs[predicted_class].item(),
        "probabilities": {
            "manipulative": manipulative_prob,
            "non_manipulative": non_manipulative_prob
        }
    }
