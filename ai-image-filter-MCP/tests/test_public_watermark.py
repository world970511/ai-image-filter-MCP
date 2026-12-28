"""정답을 아는 합성 이미지로 공개 워터마크 탐지와 정답 데이터 도구를 검사한다."""

import csv
import io

import numpy as np
import pytest
from PIL import Image

from scripts.watermark_truth import CLEAN, build, embed, evaluate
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
