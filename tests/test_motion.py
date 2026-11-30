"""Contract and safety checks that do not download or load GPU weights."""

import sys
from types import SimpleNamespace

import pytest
from PIL import Image
from pydantic import ValidationError

from backend.engine import FrameRejected
from backend.motion import BodyMotionEngine
from backend.schemas import LoadRequest, RenderConfig


def motion_guard(monkeypatch, detections):
    clock = [10.0]
    iterator = iter(detections)

    class Detector:
        def process(self, image):
            visible = next(iterator)
            points = [SimpleNamespace(visibility=visible)] * 33 if visible is not None else None
            return SimpleNamespace(
                pose_landmarks=SimpleNamespace(landmark=points) if points else None
            )

        def close(self):
            self.closed = True

    detector = Detector()
    engine = BodyMotionEngine.__new__(BodyMotionEngine)
    engine.detector = detector
    engine.reset()
    monkeypatch.setitem(sys.modules, "mediapipe", SimpleNamespace())
    monkeypatch.setattr("backend.motion.time.monotonic", lambda: clock[0])
    return engine, clock, detector


def test_blank_input_is_rejected_from_first_frame(monkeypatch):
    engine, _, _ = motion_guard(monkeypatch, [None])
    with pytest.raises(FrameRejected, match="人体"):
        engine.check_person(Image.new("RGB", (256, 384)))


def test_person_guard_tolerates_one_check_then_rejects_and_recovers(monkeypatch):
    engine, clock, _ = motion_guard(monkeypatch, [0.9, None, None, 0.9])
    image = Image.new("RGB", (256, 384))
    engine.check_person(image)
    clock[0] += 0.3
    engine.check_person(image)
    clock[0] += 0.3
    with pytest.raises(FrameRejected):
        engine.check_person(image)
    clock[0] += 0.3
    engine.check_person(image)
    assert engine.missing_checks == 0


def test_reset_requires_person_again_and_releases_detector(monkeypatch):
    engine, clock, detector = motion_guard(monkeypatch, [0.9, None])
    image = Image.new("RGB", (256, 384))
    engine.check_person(image)
    engine.reset()
    clock[0] += 0.3
    with pytest.raises(FrameRejected):
        engine.check_person(image)
    engine.close()
    assert detector.closed and engine.detector is None


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"reference_id": "a" * 32, "pose_control": True},
        {"reference_id": "a" * 32, "preserve_background": True},
    ],
)
def test_motion_rejects_missing_reference_and_incompatible_features(extra):
    with pytest.raises(ValidationError):
        RenderConfig(profile="motion", **extra)


def test_motion_config_roundtrip_and_load_contract():
    config = RenderConfig(
        profile="motion", reference_id="a" * 32, width=256, height=384, motion_mode="relative"
    )
    assert RenderConfig.model_validate_json(config.model_dump_json()) == config
    assert LoadRequest(profile="motion").profile == "motion"


def test_motion_load_rejects_external_pose_control():
    with pytest.raises(ValidationError):
        LoadRequest(profile="motion", pose_control=True)
