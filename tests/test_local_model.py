"""Unit tests for the local grounding model manager and YOLO decoder."""

from __future__ import annotations

import numpy as np

from open_skydive.anchor_snap import AnchorSnapResolver
from open_skydive.config import GroundingConfig
from open_skydive.local_model import (
    OmniParserIconGrounder,
    decode_yolo_candidates,
    model_status,
)


class _FakeInput:
    name = "images"


class _FakeSession:
    def __init__(self, output: np.ndarray) -> None:
        self._output = output

    def get_inputs(self):
        return [_FakeInput()]

    def run(self, _outputs, _feeds):
        return [self._output]


def test_decode_yolo_raw_transposed_and_end_to_end() -> None:
    # [1, 5, 2] -> two candidates: one weak, one strong near (350, 290) in 640x640 input
    raw = np.array(
        [[[100.0, 350.0], [100.0, 290.0], [40.0, 32.0], [40.0, 28.0], [0.02, 0.88]]],
        dtype=np.float32,
    )
    cands = decode_yolo_candidates(raw, input_size=640, crop_w=256, crop_h=256, min_score=0.05)
    assert len(cands) == 1
    cx, cy, conf = cands[0]
    assert abs(cx - 140.0) < 0.1
    assert abs(cy - 116.0) < 0.1
    assert abs(conf - 0.88) < 1e-4

    # End-to-end NMS format [1, 2, 6]: [x1, y1, x2, y2, score, class_id]
    nms = np.array(
        [[[300.0, 300.0, 340.0, 340.0, 0.77, 0.0], [0.0, 0.0, 10.0, 10.0, 0.01, 0.0]]],
        dtype=np.float32,
    )
    cands2 = decode_yolo_candidates(nms, input_size=640, crop_w=256, crop_h=256, min_score=0.05)
    assert len(cands2) == 1
    assert abs(cands2[0][0] - 128.0) < 0.1
    assert abs(cands2[0][1] - 128.0) < 0.1


async def test_omniparser_grounder_integrates_with_anchor_snap() -> None:
    # Center of 256x256 crop is (128, 128); target at (350, 290) in 640 => (140, 116) in 256 => dx=+12, dy=-12
    raw = np.array(
        [[[350.0], [290.0], [40.0], [40.0], [0.85]]],
        dtype=np.float32,
    )
    grounder = OmniParserIconGrounder(session=_FakeSession(raw))
    resolver = AnchorSnapResolver(GroundingConfig(), uia_resolver=None, local_grounder=grounder)
    crop = bytes([50, 50, 55, 255]) * (256 * 256)

    res = await resolver.resolve(anchor_x=500, anchor_y=300, label="Settings gear", window="App", crop_256_rgba=crop)
    assert res.status == "local_snap"
    assert (res.x, res.y) == (512, 288)
    assert res.confidence >= 0.55


def test_model_status_shape() -> None:
    status = model_status()
    assert status["repo_id"] == "onnx-community/OmniParser-v2.0_icon_detect"
    assert status["license"] == "AGPL-3.0"
