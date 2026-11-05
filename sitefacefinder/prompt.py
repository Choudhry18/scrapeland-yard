"""Prompt check with TypeSafe Jev. Only site images and phone previews go to Jev, never reference photos."""

import json
import os
import time

import cv2
import httpx

URL = "https://api.typesafe.ai/v1/systemone"
MODEL = "jev-1.14.0"  # a pinned version, so that the scores do not change when an alias moves
MIN_SIDE, MAX_SIDE = 280, 1568  # Jev rejects an image with a side outside these limits
RETRIES = 5


def api_key() -> str | None:
    return os.environ.get("TYPESAFE_API_KEY")


def prepare(img) -> bytes | None:
    """Return the image as a JPEG that Jev accepts, or None when the image is too small."""
    # cv2.imdecode applies the EXIF orientation, so the pixels are already upright.
    h, w = img.shape[:2]
    if max(h, w) > MAX_SIDE:
        scale = MAX_SIDE / max(h, w)
        img = cv2.resize(img, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
    if min(img.shape[:2]) < MIN_SIDE:
        return None
    return cv2.imencode(".jpg", img)[1].tobytes()


def score(jpeg: bytes, prompt: str) -> float:
    """Return the probability that the image shows what the prompt describes."""
    return ask(jpeg, {"": prompt})[0][""]


def ask(jpeg: bytes, prompts: dict[str, str]) -> tuple[dict[str, float], int]:
    """Ask one yes/no question for each prompt in one request. Return the scores and the input tokens."""
    # The state holds only the photo, and each prompt goes in its own question.
    # All questions see the full state. A prompt in the state can change the scores of the other prompts.
    # A backtick in a prompt refers to a state key, so the code replaces it.
    request = {
        "model": MODEL,
        "state": {"photo": "sff-photo-asset"},
        "assets": {"sff-photo-asset": {"type": "image", "part": "photo-file"}},
        "questions": {
            f"shows{k}": {"type": "noul", "instructions": f"Does `photo` show {p.replace('`', chr(39))}?"}
            for k, p in prompts.items()
        },
    }
    for attempt in range(RETRIES):
        last = attempt == RETRIES - 1
        try:
            resp = httpx.post(
                URL,
                headers={"Authorization": f"Bearer {api_key()}", "TypeSafe-Danger-Zone-Images": "true"},
                files={
                    "request": (None, json.dumps(request), "application/json"),
                    "photo-file": ("photo.jpg", jpeg, "image/jpeg"),
                },
                timeout=60,
            )
        except httpx.TransportError:  # a network timeout or a dropped connection: wait and try again
            if last:
                raise
            time.sleep(2**attempt)
            continue
        if last or (resp.status_code != 429 and resp.status_code < 500):  # rate limit, overload, server error: try again
            break
        time.sleep(2**attempt)
    resp.raise_for_status()
    body = resp.json()
    tokens = int((body.get("usage") or {}).get("input_tokens") or 0)
    return {k: float(body["answers"][f"shows{k}"]["noul"]) for k in prompts}, tokens
