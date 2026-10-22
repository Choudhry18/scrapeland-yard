"""Face detection and embeddings with InsightFace."""

from functools import cache

import cv2
import numpy as np


@cache
def _model():
    from insightface.app import FaceAnalysis

    model = FaceAnalysis(
        allowed_modules=["detection", "recognition"],
        providers=["CPUExecutionProvider"],
    )
    model.prepare(ctx_id=-1)
    return model


def decode(data: bytes):
    """Return a BGR image, or None when the bytes are not a readable image."""
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def detect(img) -> list[tuple[list[int], np.ndarray]]:
    """Return (bbox, normed embedding) for each face in the image."""
    return [
        ([int(v) for v in face.bbox], face.normed_embedding)
        for face in _model().get(img)
        if face.normed_embedding is not None
    ]
