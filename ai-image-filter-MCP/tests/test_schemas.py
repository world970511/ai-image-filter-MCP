"""공용 스키마의 규칙과 문자열 정리를 확인하는 테스트."""

import pytest
from pydantic import ValidationError

from src.schemas import AnalysisRequest, EvidenceReport
from src.textutil import clean_text

# 리포트에 항상 필요한 최소 내용
BASE = {"mode": "local", "file_info": {"c2pa": {"status": "not_found"}}}
CONFIRMATION = {"ai_usage": "generated", "basis": "unsigned"}
DETECTORS = [
    {"detector": name, "status": "skipped", "skip_reason": "engine_disabled"}
    for name in ("watermark", "ai_model", "regeneration")
]


def test_valid_reports():
    """확정 리포트와 미확정 리포트의 올바른 형태를 받아들인다."""
    EvidenceReport(**BASE, status="confirmed", confirmation=CONFIRMATION)
    EvidenceReport(**BASE, status="needs_judgment", detectors=DETECTORS)


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "confirmed"},  # 확정인데 근거가 없음
        {"status": "confirmed", "confirmation": CONFIRMATION, "detectors": DETECTORS},
        {"status": "needs_judgment", "detectors": DETECTORS[:2]},  # 탐지기 하나가 빠짐
        {"status": "needs_judgment", "confirmation": CONFIRMATION, "detectors": DETECTORS},
        {  # 확률이 1을 넘음
            "status": "needs_judgment",
            "detectors": [{**DETECTORS[0], "probability": 1.5}, *DETECTORS[1:]],
        },
    ],
)
def test_invalid_reports(fields):
    """상태와 내용이 어긋난 리포트는 거부한다."""
    with pytest.raises(ValidationError):
        EvidenceReport(**BASE, **fields)


@pytest.mark.parametrize("fields", [{}, {"image_url": "https://a", "image_path": "b.png"}])
def test_request_needs_exactly_one_image(fields):
    """이미지가 없거나 둘 이상인 요청은 거부한다."""
    with pytest.raises(ValidationError):
        AnalysisRequest(**fields)


def test_clean_text():
    """제어 문자와 보이지 않는 문자를 지우고, 길면 자른 뒤 표시한다."""
    assert clean_text("a\x00b\u202ec\nd") == ("abc\nd", False)
    assert clean_text("x" * 11, limit=10) == ("x" * 10, True)
    assert clean_text("\x00" * 100 + "x", limit=10) == ("", True)
