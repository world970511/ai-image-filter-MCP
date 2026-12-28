"""실제 이미지 없이 반복 신호, 대역 결손, 오탐 방지와 분기 순서를 검사한다."""

import io
import json

import numpy as np
import pytest
from PIL import Image

from src.adapters import detection_engine as engine
from src.adapters.calibrate import build
from src.pipeline import analyze_bytes


def sample(seed, offset=0, marked=True):
    """독립 노이즈 위에 위치가 알려진 네 개의 약한 주기 성분을 합성한다."""
    y, x = np.indices((384, 384))
    pixels = np.random.default_rng(seed).normal(128, 6, x.shape)
    if marked:
        for a, b in [(12, 23), (24, 14), (30, 35), (15, 42)]:
            pixels += 3 * np.sin(2 * np.pi * (x * (a + offset) + y * b) / 128)
    out = io.BytesIO()
    Image.fromarray(pixels.astype("uint8")).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    """두 출처를 모사한 서로 다른 기준을 메모리 원본으로 등록한다."""
    monkeypatch.setenv("WATERMARK_PROFILE_DIR", str(tmp_path))
    for offset, source in enumerate(engine.SOURCES):
        files = [io.BytesIO(sample(i, offset * 7)) for i in range(5)]
        record = build(source, files)
        (tmp_path / f"{source}-384x384.json").write_text(json.dumps(record))
    return tmp_path


@pytest.mark.parametrize("source, offset", [("gpt", 0), ("gemini", 7)])
def test_independent_match(source, offset, profiles, monkeypatch):
    """등록에 쓰지 않은 이미지에서만 검사하고 일치하면 후속 검사를 막는다."""
    def fail(*args):
        """제거 검사가 잘못 호출되면 실패한다."""
        pytest.fail("제거 검사를 건너뛰어야 합니다.")

    monkeypatch.setattr(engine, "removal", fail)
    report = analyze_bytes(sample(91, offset), "local")
    result = report.detectors[0]
    assert result.details["candidates"] == [source]
    assert result.details["removal"]["status"] == "not_run"
    assert result.probability is None and report.status == "needs_judgment"


def test_negative_and_bad_profile(profiles):
    """무관한 노이즈에 오탐하지 않으며 잘못된 설정은 미검출과 구분한다."""
    data = sample(99, marked=False)
    result = engine.detect_watermark(data)
    assert result.details["outcome"] == "not_detected"
    assert result.details["removal"]["status"] == "no_evidence"
    (profiles / "gpt-384x384.json").write_text("{}")
    assert engine.detect_watermark(data).status == "error"


def test_notches(profiles, monkeypatch):
    """합성 스펙트럼에서 같은 결손도 기준이 있을 때만 제거 의심으로 분류한다."""
    spectra = np.full((8, 128, 65), 50.0)
    for y, x in [(23, 12), (14, 24), (35, 30)]:
        spectra[:, y, x] = 1
    monkeypatch.setattr(engine, "measure", lambda _: ((384, 384), spectra))
    result = engine.detect_watermark(sample(99, marked=False))
    assert result.details["removal"]["status"] == "suspected"
    monkeypatch.delenv("WATERMARK_PROFILE_DIR")
    result = engine.detect_watermark(sample(99, marked=False))
    assert result.details["outcome"] == "no_profile"
    assert result.details["removal"]["status"] == "spectral_anomaly"


def test_reject_duplicates():
    """같은 원본을 여러 번 제시해도 기준을 만들지 않는다."""
    with pytest.raises(ValueError, match="서로 다른"):
        build("gpt", [io.BytesIO(sample(0)) for _ in range(5)])


def test_pixel_notches(profiles):
    """세 개의 빈 대역을 가진 무작위 질감을 합성하여 PNG 디코딩부터 검증한다."""
    y, x = np.indices((384, 193))
    noise = np.random.default_rng(77).normal(0, 20, (384, 384))
    spectrum = np.fft.rfft2(noise)
    for a, b in [(12, 23), (24, 14), (30, 35)]:
        spectrum[(x - 3 * a)**2 + (y - 3 * b)**2 <= 8**2] = 0
    pixels = np.clip(np.fft.irfft2(spectrum) + 128, 0, 255).astype("uint8")
    out = io.BytesIO()
    Image.fromarray(pixels).save(out, "PNG")
    report = analyze_bytes(out.getvalue(), "web")
    assert report.status == "needs_judgment"
    trace = report.detectors[0].details["removal"]
    assert trace["status"] == "suspected", trace
    assert trace["profile_overlaps"]["gpt"] >= 2


def test_cli_keeps_existing_profile(tmp_path, monkeypatch):
    """명령줄로 기준을 등록하고, 이미 있는 기준 파일은 덮어쓰지 않는다."""
    import sys

    from src.adapters.calibrate import main

    inputs = tmp_path / "inputs"
    inputs.mkdir()
    for i in range(5):
        (inputs / f"{i}.png").write_bytes(sample(i))
    monkeypatch.setattr(sys, "argv", ["calibrate", "gpt", str(inputs), str(tmp_path)])
    monkeypatch.setenv("WATERMARK_PROFILE_DIR", str(tmp_path))
    main()

    assert engine.detect_watermark(sample(88)).details["candidates"] == ["gpt"]
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2


def test_profile_without_bins_is_rejected(profiles):
    """주파수 좌표가 없는 기준(예전 위상 전용 형식)은 잘못된 기준으로 처리한다."""
    record = {"version": 1, "source": "gpt", "size": [384, 384], "bins": [], "phase": [[1, 0.5]]}
    (profiles / "gpt-384x384.json").write_text(json.dumps(record))

    assert engine.detect_watermark(sample(99)).status == "error"
