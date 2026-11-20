import mimetypes
import os
import time

import requests
from dotenv import load_dotenv

load_dotenv()

# The Qwen (Colab/ngrok) base URL is read from ONE environment variable so it
# never lives in source control. Set it in .env after every Colab restart:
#     QWEN_BASE_URL=https://<your-tunnel>.ngrok-free.dev
QWEN_ENV_VAR = "QWEN_BASE_URL"
_ENDPOINT_PATH = "/analyze-image"

_IMAGE_MIME = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".bmp": "image/bmp", ".gif": "image/gif",
    ".tif": "image/tiff", ".tiff": "image/tiff",
}

# Keys the downstream context/report already render with dedicated labels.
KNOWN_VISUAL_FACTS = ("scene_description", "objects")
KNOWN_OBSERVATIONS = ("emotional_tone", "urgency_cues", "fear_cues",
                      "visual_persuasion", "propaganda_elements")

_INVALID_RESPONSE_MSG = "Image analysis service returned an invalid response."


class VisionServiceError(Exception):
    """Raised when the Qwen vision service cannot give a usable result.

    ``public_message`` is safe to show to users (no URLs / internals);
    ``detail`` is for server logs only.  ``status_code`` is the HTTP status the
    API should answer with: 503 unavailable, 504 timeout, 502 invalid upstream.
    """

    def __init__(self, status_code: int, public_message: str, detail: str = ""):
        super().__init__(public_message)
        self.status_code = status_code
        self.public_message = public_message
        self.detail = detail


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------

def _endpoint() -> str:
    base = os.getenv(QWEN_ENV_VAR, "").strip().rstrip("/")
    if not base.lower().startswith(("http://", "https://")):
        raise VisionServiceError(
            503, "Image analysis service is not configured.",
            f"{QWEN_ENV_VAR} is not set to an http(s) URL",
        )
    return base if base.endswith(_ENDPOINT_PATH) else base + _ENDPOINT_PATH


def _image_mime(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    return _IMAGE_MIME.get(ext) or mimetypes.guess_type(path)[0] or "application/octet-stream"


def as_dict(value) -> dict:
    """Return value if it is a dict, else {} (null / wrong-type sections)."""
    return value if isinstance(value, dict) else {}


def format_cue(value) -> str:
    """Render any JSON value (list, str, dict, scalar) as one readable line."""
    if value is None:
        return "none"
    if isinstance(value, (list, tuple, set)):
        items = [format_cue(v) for v in value if v not in (None, "")]
        return ", ".join(i for i in items if i != "none") or "none"
    if isinstance(value, dict):
        items = [f"{k}: {format_cue(v)}" for k, v in value.items()]
        return "; ".join(items) or "none"
    return str(value).strip() or "none"


def cue_label(key: str) -> str:
    return str(key).replace("_", " ").strip().title()


def extra_items(section, known) -> list:
    """(label, formatted value) for every key of ``section`` not in ``known``."""
    return [(cue_label(k), format_cue(v)) for k, v in as_dict(section).items() if k not in known]


def _validate_response(result) -> dict:
    """Require a dict with meaningful image-analysis content; null sections -> {}."""
    if not isinstance(result, dict):
        raise VisionServiceError(502, _INVALID_RESPONSE_MSG, f"response is {type(result).__name__}, not an object")

    cleaned = dict(result)
    for section in ("visual_facts", "psychological_observations"):
        if section in cleaned and not isinstance(cleaned[section], dict):
            cleaned[section] = {}

    if not (cleaned.get("visual_facts") or cleaned.get("psychological_observations")):
        raise VisionServiceError(502, _INVALID_RESPONSE_MSG, "no visual_facts or psychological_observations content")
    return cleaned


# ----------------------------------------------------------------------
# Public interface
# ----------------------------------------------------------------------

def analyze_image(image_path: str):
    """
    Sends an image to the Qwen Vision API and returns the validated JSON response.

    Raises VisionServiceError (503 / 504 / 502) for every upstream failure.
    """

    total_start = time.perf_counter()

    print("\n========== QWEN VISION SERVICE ==========")

    url = _endpoint()

    # ------------------------------------------------
    # Stage 1 : Open Image
    # ------------------------------------------------
    stage = time.perf_counter()

    with open(image_path, "rb") as f:

        print(f"✅ Image opened ({time.perf_counter() - stage:.3f}s)")

        # --------------------------------------------
        # Stage 2 : Send Request
        # --------------------------------------------
        headers = {
            "ngrok-skip-browser-warning": "true"
        }

        stage = time.perf_counter()

        print("📤 Sending image to Qwen API...")

        try:
            response = requests.post(
                url,
                files={"upload": (os.path.basename(image_path), f, _image_mime(image_path))},
                headers=headers,
                timeout=(10, 300)
            )
        except requests.ConnectTimeout as exc:
            raise VisionServiceError(503, "Image analysis service is unavailable.", type(exc).__name__) from None
        except requests.Timeout as exc:
            raise VisionServiceError(504, "Image analysis service timed out.", type(exc).__name__) from None
        except requests.ConnectionError as exc:
            raise VisionServiceError(503, "Image analysis service is unavailable.", type(exc).__name__) from None
        except requests.RequestException as exc:
            raise VisionServiceError(502, _INVALID_RESPONSE_MSG, type(exc).__name__) from None

        print(f"✅ API responded ({time.perf_counter() - stage:.2f}s)")

    # ------------------------------------------------
    # Stage 3 : Validate Response
    # ------------------------------------------------
    stage = time.perf_counter()

    if response.headers.get("Ngrok-Error-Code"):
        # ngrok edge answers for a tunnel that is offline / expired
        raise VisionServiceError(503, "Image analysis service is unavailable.", f"ngrok {response.headers['Ngrok-Error-Code']}")
    if response.status_code >= 400:
        if response.status_code in (503, 504):
            msg = "Image analysis service is unavailable." if response.status_code == 503 else "Image analysis service timed out."
            raise VisionServiceError(response.status_code, msg, f"upstream HTTP {response.status_code}")
        raise VisionServiceError(502, _INVALID_RESPONSE_MSG, f"upstream HTTP {response.status_code}")

    print(f"✅ Response validated ({time.perf_counter() - stage:.3f}s)")

    # ------------------------------------------------
    # Stage 4 : Parse JSON
    # ------------------------------------------------
    stage = time.perf_counter()

    try:
        result = response.json()
    except ValueError:
        raise VisionServiceError(502, _INVALID_RESPONSE_MSG, "response body is not valid JSON") from None

    result = _validate_response(result)

    print(f"✅ JSON parsed ({time.perf_counter() - stage:.3f}s)")

    # ------------------------------------------------
    # Total Time
    # ------------------------------------------------
    total = time.perf_counter() - total_start

    print(f"\n🎯 Total Vision Service Time : {total:.2f} seconds")
    print("=========================================\n")

    return result
