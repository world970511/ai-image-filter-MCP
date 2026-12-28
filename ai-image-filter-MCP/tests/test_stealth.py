"""메모리에서 독립적으로 심은 PNG 스텔스 정보의 판독과 노출 방지를 검사한다."""

import gzip
import io
import json

import numpy as np
import pytest
from PIL import Image

from src.adapters.detection_engine import detect_watermark
from src.pipeline import analyze_bytes


def hidden_png(payload, *, signature=b"stealth_pngcomp", length=None, size=(64, 64)):
    """압축 바이트를 알파의 열 우선 최하위 비트에 심어 PNG 바이트로 반환한다."""
    # 운영 판독 코드를 사용하지 않아 순회 방향과 비트 순서의 회귀를 잡는다.
    stream = signature + (len(payload) * 8 if length is None else length).to_bytes(4, "big") + payload
    bits = [(byte >> shift) & 1 for byte in stream for shift in range(7, -1, -1)]
    width, height = size
    pixels = np.full((height, width, 4), 255, dtype=np.uint8)
    for index, bit in enumerate(bits[:width * height]):
        x, y = divmod(index, height)
        pixels[y, x, 3] = 254 | bit
    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, "PNG")
    return buffer.getvalue()


def compressed(record):
    """테스트 메타데이터를 UTF-8 JSON gzip 바이트로 변환한다."""
    return gzip.compress(json.dumps(record, ensure_ascii=False).encode("utf-8"))


@pytest.mark.parametrize("tool", ["NovelAI", "ComfyUI", "AUTOMATIC1111"])
def test_small_png_finds_exact_tool_without_leaking_metadata(tool):
    """작은 PNG에서도 허용 도구만 찾고 프롬프트나 임의 필드를 내보내지 않는다."""
    secret = "비공개_prompt_731"
    result = detect_watermark(hidden_png(compressed({"Software": tool, "prompt": secret, "private": 123})))

    assert result.status == "ok"
    assert result.details["outcome"] == "stealth_match"
    assert result.details["stealth"] == {"format": "stealth_pngcomp", "tool": tool}
    assert result.probability is None
    assert secret not in result.model_dump_json()
    assert "private" not in result.model_dump_json()


@pytest.mark.parametrize("record", [{}, {"Software": "Other"}, {"Software": "novelai"},
                                     {"Software": "NovelAI suffix"}, {"Software": ["NovelAI"]}])
def test_unknown_software_is_still_a_format_match(record):
    """올바른 객체의 형식과 알려진 도구의 정확한 식별을 구분한다."""
    result = detect_watermark(hidden_png(compressed(record)))

    assert result.details["outcome"] == "stealth_match"
    assert result.details["stealth"] == {"format": "stealth_pngcomp", "tool": None}


@pytest.mark.parametrize("payload,options", [
    (b"broken gzip", {}),
    (gzip.compress(b"{invalid-json"), {}),
    (gzip.compress(b"\xff"), {}),
    (compressed(["NovelAI"]), {}),
    (compressed({"Software": "NovelAI"}), {"signature": b"stealth_pnginfo"}),
    (compressed({"Software": "NovelAI"}), {"length": 0}),
    (compressed({"Software": "NovelAI"}), {"length": 7}),
    (compressed({"Software": "NovelAI"}), {"length": 2**32 - 1}),
    (gzip.compress(b'{"prompt":"' + b"x" * (1024 * 1024) + b'"}'), {}),
])
def test_malformed_or_oversized_payload_does_not_replace_existing_analysis(payload, options):
    """손상·과대·잘못된 구조는 스텔스 일치로 보지 않고 기존 검사를 유지한다."""
    result = detect_watermark(hidden_png(payload, size=(256, 256), **options))

    assert result.status == "ok"
    assert result.details.get("stealth") is None
    assert result.details["outcome"] != "stealth_match"
    assert result.details["public_watermark"]["matches"] == []


def test_stealth_report_keeps_origin_unconfirmed():
    """직사각 PNG에서 도구명만 웹 근거로 표시하고 숨긴 원문은 공개하지 않는다."""
    record = {"Software": "NovelAI", "Comment": json.dumps({"prompt": "secret_731"})}
    report = analyze_bytes(hidden_png(compressed(record), size=(73, 51)), "web")

    assert report.status == "needs_judgment"
    assert "NovelAI" in report.detectors[0].evidence[0]
    assert "secret_731" not in report.model_dump_json()


def test_truncated_image_capacity_is_not_a_match():
    """길이 헤더보다 실제 알파 비트가 부족하면 부분 메타데이터를 사용하지 않는다."""
    result = detect_watermark(hidden_png(compressed({"Software": "NovelAI"}), size=(16, 16)))

    assert result.details.get("stealth") is None


def test_public_match_keeps_precedence_and_both_summaries(monkeypatch):
    """공개 신호와 함께 발견되면 기존 우선순위와 안전한 스텔스 요약을 함께 유지한다."""
    from src.adapters import detection_engine

    # 공개 판독 자체는 별도 정답 테스트가 담당하고 여기서는 통합 분기만 격리한다.
    monkeypatch.setattr(detection_engine, "find_public_watermarks", lambda data: {"matches": ["SDXL"]})
    result = detect_watermark(hidden_png(compressed({"Software": "NovelAI"}), size=(256, 256)))

    assert result.details["outcome"] == "public_match"
    assert result.details["stealth"] == {"format": "stealth_pngcomp", "tool": "NovelAI"}
    assert result.details["public_watermark"]["matches"] == ["SDXL"]
    assert result.details["removal"]["status"] == "not_run"
