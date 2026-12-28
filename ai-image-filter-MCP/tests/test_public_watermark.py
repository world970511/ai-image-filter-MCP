"""정답을 아는 합성 이미지로 공개 워터마크 탐지와 정답 데이터 도구를 검사한다."""

import csv
import io

import numpy as np
import pytest
from PIL import Image

from scripts.watermark_truth import CLEAN, build, embed, evaluate
from src.adapters import detection_engine, public_watermark
from src.adapters.public_watermark import PATTERNS, find_public_watermarks
from src.pipeline import analyze_bytes


def photo(seed: int = 0, tint: tuple[int, int, int] = (150, 120, 90)) -> np.ndarray:
    """실제 사진처럼 색이 위치마다 다른 512×384 가짜 사진을 만든다.

    색 변화가 거의 없으면 원본 라이브러리로 심고 읽어도 비트가 깨진다.
    """
    y, x = np.indices((384, 512))
    wave = 30 * np.sin(x / 60 + seed) + 25 * np.cos(y / 45)
    rng = np.random.default_rng(seed)
    # 큰 색 얼룩을 더해 색차(U)에 변화를 준다.
    patches = rng.normal(0, 22, (48, 64, 3)).repeat(8, axis=0).repeat(8, axis=1)
    noise = rng.normal(0, 3, (384, 512, 3))
    return np.clip(np.array(tint) + wave[..., None] + patches + noise, 0, 255).astype(np.uint8)


def encode(rgb: np.ndarray, kind: str = "PNG", **options) -> bytes:
    """배열을 이미지 바이트로 만든다."""
    buffer = io.BytesIO()
    Image.fromarray(rgb).save(buffer, kind, **options)
    return buffer.getvalue()


@pytest.mark.parametrize("name", PATTERNS)
@pytest.mark.parametrize("tint", [(170, 120, 80), (80, 120, 170)], ids=["warm", "cool"])
def test_embedded_watermark_is_found(name, tint):
    """따뜻한 색과 차가운 색 모두에서 심은 이름만 정확히 찾는다."""
    found = find_public_watermarks(encode(embed(photo(tint=tint), name)))

    assert found["matches"] == [name]


@pytest.mark.parametrize("seed", range(5))
def test_clean_image_is_not_matched(seed):
    """워터마크를 심지 않은 이미지에서는 아무것도 찾지 않는다."""
    assert find_public_watermarks(encode(photo(seed)))["matches"] == []


@pytest.mark.parametrize("color", [(0, 0, 0), (255, 255, 255), (30, 90, 200)])
def test_flat_image_is_not_matched(color):
    """단색 이미지는 비교할 근거가 없으므로 일치로 보지 않는다."""
    flat = np.full((256, 256, 3), color, dtype=np.uint8)

    assert find_public_watermarks(encode(flat))["matches"] == []


def test_random_patterns_do_not_match(monkeypatch):
    """같은 이미지를 무작위 값 2,000개와 비교해도 기준을 넘지 않는다."""
    from src.adapters import public_watermark as module

    rng = np.random.default_rng(1)
    random = {str(i): rng.integers(0, 2, 48).astype(np.uint8) for i in range(2000)}
    monkeypatch.setattr(module, "PATTERNS", random)

    assert module.find_public_watermarks(encode(embed(photo(), "SDXL")))["matches"] == []


def test_match_stays_unconfirmed():
    """공개 워터마크가 있어도 확정하거나 확률을 만들지 않고, 제거 검사는 건너뛴다."""
    report = analyze_bytes(encode(embed(photo(), "SDXL")), "web")
    result = report.detectors[0]

    assert report.status == "needs_judgment"
    assert result.details["outcome"] == "public_match"
    assert result.details["removal"]["status"] == "not_run"
    assert result.probability is None
    assert "SDXL" in result.evidence[0]


def test_truth_dataset(tmp_path):
    """정답표에 모든 조합이 있고, 채점 결과가 정답과 맞으며, 기존 폴더는 지킨다."""
    photos = tmp_path / "photos"
    photos.mkdir()
    (photos / "a.png").write_bytes(encode(photo()))
    (photos / "small.png").write_bytes(encode(photo()[:100, :100]))
    output = tmp_path / "truth"

    assert build(photos, output) == 4
    with (output / "labels.csv").open(encoding="utf-8-sig") as file:
        assert [row["watermark"] for row in csv.DictReader(file)] == [CLEAN, *PATTERNS]
    original = evaluate(output)[0]
    assert original[CLEAN] == "0/1"
    assert [original[name] for name in PATTERNS] == ["1/1"] * 3
    with pytest.raises(FileExistsError):
        build(photos, output)


@pytest.mark.parametrize("name", ["SDXL", "FLUX"])
def test_jpeg_recovers_only_after_correction(name, monkeypatch):
    """실제 JPEG 색차 압축으로 약해진 공개 신호를 보정 경로에서만 복구한다."""
    monkeypatch.delenv("WATERMARK_PROFILE_DIR", raising=False)
    data = encode(embed(photo(0), name), "JPEG", quality=95, subsampling=2)
    report = analyze_bytes(data, "web")
    result = report.detectors[0]

    assert report.status == "needs_judgment" and result.probability is None
    assert result.details["public_watermark"]["matches"] == []
    assert result.details["corrected_watermark"]["matches"] == [name]
    assert result.details["removal"]["status"] == "not_run"
    assert name in result.evidence[0] and "보정" in result.evidence[0]


def test_correction_threshold_before_rounding(monkeypatch):
    """표시용 반올림으로 임계값에 도달한 보정 결과는 제외한다."""
    monkeypatch.setattr(public_watermark, "compare", lambda *_: (0.6499, 0.5))
    assert not find_public_watermarks(encode(photo()), corrected=True)["matches"]


@pytest.fixture
def fallback_environment(monkeypatch):
    """픽셀 분석을 고정해 보정과 제거 검사의 호출 순서만 관찰한다."""
    events = []
    raw = {"matches": [], "scores": {"SDXL": {"correlation": 0.1}}}
    corrected = {"matches": [], "scores": {"SDXL": {"correlation": 0.2}}}
    trace = {"status": "no_evidence"}
    monkeypatch.setattr(detection_engine, "find_stealth", lambda data: None)
    monkeypatch.setattr(detection_engine, "measure", lambda data: ((512, 384), np.zeros((4, 2))))
    monkeypatch.setattr(detection_engine, "_profiles", lambda size: {})
    monkeypatch.setattr(detection_engine, "peaks", lambda spectra: np.zeros(8, dtype=bool))

    def find(data, corrected=False):
        """원본과 보정 결과를 구분하고 호출 순서를 남긴다."""
        events.append("corrected" if corrected else "raw")
        return result["corrected"] if corrected else raw

    def remove(spectra, profiles):
        """보정이 끝난 뒤 제거 검사가 실행됐는지 기록한다."""
        events.append("removal")
        return trace

    result = {"raw": raw, "corrected": corrected, "trace": trace, "events": events}
    monkeypatch.setattr(detection_engine, "find_public_watermarks", find)
    monkeypatch.setattr(detection_engine, "removal", remove)
    return result


def test_corrected_match_precedes_removal(fallback_environment):
    """원본 실패 뒤 한 번 보정해 성공하면 미확정 근거를 반환하고 제거를 생략한다."""
    state = fallback_environment
    state["corrected"]["matches"] = ["SDXL"]
    result = detection_engine.detect_watermark(b"fixture")

    assert state["events"] == ["raw", "corrected"]
    assert result.status == "ok" and result.probability is None
    assert result.details["outcome"] == "public_match"
    assert result.details["public_watermark"] == state["raw"]
    assert result.details["corrected_watermark"] == state["corrected"]
    assert result.details["removal"]["status"] == "not_run"
    assert any("보정" in item and "SDXL" in item for item in result.evidence)


@pytest.mark.parametrize("profiles", [{}, {"gpt": {1, 2, 3, 4}}])
def test_corrected_miss_preserves_existing_result(fallback_environment, monkeypatch, profiles):
    """보정도 실패하면 원본 점수와 기존 미검출 및 제거 결과를 보존한다."""
    state = fallback_environment
    monkeypatch.setattr(detection_engine, "_profiles", lambda size: profiles)
    result = detection_engine.detect_watermark(b"fixture")

    assert state["events"] == ["raw", "corrected", "removal"]
    assert result.details["outcome"] == ("not_detected" if profiles else "no_profile")
    assert result.details["public_watermark"] == state["raw"]
    assert result.details["corrected_watermark"] == state["corrected"]
    assert result.details["removal"] == state["trace"]
    assert result.probability is None
    assert any("찾지 못했습니다" in item for item in result.evidence)


@pytest.mark.parametrize("kind", ["raw", "stealth", "profile", "small"])
def test_existing_signal_skips_correction(fallback_environment, monkeypatch, kind):
    """기존 일치 근거 또는 크기 미달이면 보정과 제거를 실행하지 않는다."""
    state = fallback_environment
    if kind == "raw":
        state["raw"]["matches"] = ["FLUX"]
    elif kind == "stealth":
        monkeypatch.setattr(detection_engine, "find_stealth", lambda data: {
            "format": "stealth_pngcomp", "tool": "NovelAI"})
    elif kind == "profile":
        monkeypatch.setattr(detection_engine, "_profiles", lambda size: {"gpt": {0, 1, 2, 3}})
        monkeypatch.setattr(detection_engine, "peaks", lambda spectra: np.ones(8, dtype=bool))
    else:
        monkeypatch.setattr(detection_engine, "measure", lambda data: ((80, 80), None))
    result = detection_engine.detect_watermark(b"fixture")

    assert state["events"] == ([] if kind == "small" else ["raw"])
    assert "corrected_watermark" not in result.details
    if kind == "small":
        assert result.status == "skipped" and result.skip_reason == "unsupported_size"
    else:
        assert result.details["outcome"] == {
            "raw": "public_match", "stealth": "stealth_match", "profile": "profile_match"}[kind]
        assert result.details["removal"]["status"] == "not_run"


@pytest.mark.parametrize("as_float", [False, True])
def test_corrected_haar_math_on_odd_image(as_float):
    """홀수 크기 합성 영상에서 독립 계산한 Haar 보정 비트와 실제 판독을 비교한다."""
    rgb = np.random.default_rng(28).integers(0, 256, (267, 269, 3), dtype=np.uint8)
    # 버려지는 가장자리와 정수·실수 색차 변환을 각각 재현한다.
    red, green, blue = np.moveaxis(rgb[:264, :264].astype(np.float32 if as_float else np.int32), 2, 0)
    if as_float:
        chroma = 0.492 * (blue - (0.299 * red + 0.587 * green + 0.114 * blue)) + 0.5
    else:
        luma = (4899 * red + 9617 * green + 1868 * blue + 8192) >> 14
        chroma = np.clip(((blue - luma) * 8061 + (128 << 14) + 8192) >> 14, 0, 255).astype(np.float32)
    low = sum(chroma[y::2, x::2] for y in (0, 1) for x in (0, 1)) / 2
    neighbor = sum(np.roll(low, shift, axis) for axis in (0, 1) for shift in (-1, 1)) / 4
    sharpened = low + 0.5 * (low - neighbor)

    def expected_bits(values):
        """보정한 저주파 블록의 최대 계수에서 기대 비트를 독립 계산한다."""
        blocks = values.reshape(33, 4, 33, 4).swapaxes(1, 2).reshape(-1, 16)
        return (np.abs(blocks[:, 1:]).max(axis=1) % 36 > 18).astype(np.uint8)

    baseline = public_watermark.read_blocks(rgb, as_float)
    actual = public_watermark.read_blocks(rgb, as_float, corrected=True)
    np.testing.assert_array_equal(baseline, expected_bits(low))
    np.testing.assert_array_equal(actual, expected_bits(sharpened))
    assert np.any(actual != baseline)


def test_public_reader_defaults_to_original(monkeypatch):
    """공개 함수의 기본 호출은 원본이며 명시한 보정 플래그만 두 색차 판독에 전달한다."""
    calls = []
    original = public_watermark.read_blocks

    def read(rgb, as_float, corrected=False):
        """실제 판독을 유지하면서 색차별 보정 여부를 관찰한다."""
        calls.append((as_float, corrected))
        return original(rgb, as_float, corrected=corrected)

    monkeypatch.setattr(public_watermark, "read_blocks", read)
    data = encode(photo())
    public_watermark.find_public_watermarks(data)
    public_watermark.find_public_watermarks(data, corrected=True)
    assert calls == [(False, False), (True, False), (False, True), (True, True)]
