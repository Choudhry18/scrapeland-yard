"""Face detection and embeddings with InsightFace."""

import threading
from functools import cache

import cv2
import numpy as np

MIN_FACE = 24  # smaller faces give unreliable embeddings; no real match above the cutoff came from one

_lock = threading.Lock()  # one image at a time, so that parallel threads do not compete for the GPU


@cache
def _model():
    from insightface.app import FaceAnalysis

    # The default providers use CoreML on a Mac and the CPU on other computers.
    # ctx_id=-1 would force the CPU, so it must not be used.
    model = FaceAnalysis(allowed_modules=["detection", "recognition"])
    model.prepare(ctx_id=0)
    return model


def decode(data: bytes):
    """Return a BGR image, or None when the bytes are not a readable image."""
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def count(img, min_share: float) -> int:
    """Return the number of faces that cover min_share of the image or more. This finds faces but does not identify them."""
    h, w = img.shape[:2]
    with _lock:
        bboxes, _ = _model().det_model.detect(img, max_num=0, metric="default")
    return int(sum((x2 - x1) * (y2 - y1) >= min_share * h * w for x1, y1, x2, y2, _ in bboxes))


def detect(img) -> list[tuple[list[int], np.ndarray]]:
    """Return (bbox, normed embedding) for each face in the image that is large enough."""
    from insightface.app.common import Face

    model = _model()
    found = []
    with _lock:
        bboxes, kpss = model.det_model.detect(img, max_num=0, metric="default")
        for det, kps in zip(bboxes, kpss):
            bbox = [int(v) for v in det[:4]]
            if min(bbox[2] - bbox[0], bbox[3] - bbox[1]) < MIN_FACE:
                continue  # skip the recognition step, which is the slow part for group photos
            face = Face(bbox=det[:4], kps=kps, det_score=det[4])
            model.models["recognition"].get(img, face)
            if face.normed_embedding is not None:
                found.append((bbox, face.normed_embedding))
    return found
