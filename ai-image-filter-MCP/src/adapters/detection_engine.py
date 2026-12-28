"""공개 워터마크와 등록한 주파수 기준을 찾고, 없을 때만 제거 정황을 조사한다."""

import json
import os
from pathlib import Path

import numpy as np

from src.schemas import DetectorResult
from .public_watermark import PATTERNS, find_public_watermarks
from .spectrum import measure, peaks, removal
from .stealth import find_stealth

SOURCES = ("gpt", "gemini")


def _profiles(size: tuple[int, int]) -> dict[str, set[int]]:
    """운영자가 지정한 로컬 디렉터리에서 같은 해상도의 기준만 읽는다."""
    directory = os.environ.get("WATERMARK_PROFILE_DIR")
    profiles = {}
    if directory:
        for source in SOURCES:
            file = Path(directory) / f"{source}-{size[0]}x{size[1]}.json"
            if not file.exists():
                continue
            record = json.loads(file.read_text(encoding="utf-8"))
            if (not isinstance(record, dict) or record.get("version") != 1
                    or record.get("source") != source or record.get("size") != list(size)):
                raise ValueError("기준 정보 불일치")
            bins = record.get("bins")
            if (not isinstance(bins, list) or not 4 <= len(bins) <= 64
                    or any(type(i) is not int or not 0 <= i < 128 * 65 for i in bins)
                    or len(set(bins)) != len(bins)):
                raise ValueError("잘못된 주파수 목록")
            profiles[source] = set(bins)
    return profiles


def detect_watermark(data: bytes) -> DetectorResult:
    """입력 검사가 끝난 이미지에서 원본 및 필요할 때 보정한 로컬 분석 근거를 반환한다."""
    # 스텔스는 FFT 타일 크기와 무관하므로 작은 PNG도 먼저 확인한다.
    stealth = find_stealth(data)
    stealth_evidence = []
    if stealth:
        # 웹 화면에는 근거 문장만 보이므로 검증한 고정 이름만 표시한다.
        tool = stealth["tool"]
        label = f"기록된 도구는 {tool}입니다." if tool else "도구 이름은 확인할 수 없습니다."
        stealth_evidence.append(
            f"PNG 알파 채널에서 스텔스 기록을 찾았습니다. {label} "
            "다른 사람이 넣을 수 있어 출처는 미확정입니다."
        )
    try:
        size, spectra = measure(data)
        if spectra is None:
            if stealth:
                return DetectorResult(detector="watermark", status="ok",
                                      details={"method": "stealth_pngcomp", "stealth": stealth,
                                               "removal": {"status": "not_run"},
                                               "outcome": "stealth_match"},
                                      evidence=stealth_evidence)
            return DetectorResult(detector="watermark", status="skipped",
                                  skip_reason="unsupported_size")
        public = find_public_watermarks(data)
        profiles = {} if stealth else _profiles(size)
    except (OSError, ValueError, SyntaxError, OverflowError, RuntimeError):
        # 경로·파일 내용이 결과에 섞이지 않도록 고정 문구만 사용한다.
        return DetectorResult(detector="watermark", status="error",
                              error="픽셀 또는 로컬 기준 파일을 읽지 못했습니다.")

    details = {"method": "local_fft_v1", "public_watermark": public, "profiles": list(profiles),
               "usable_tiles": len(spectra), "removal": {"status": "not_run"}}
    if stealth:
        details["stealth"] = stealth
    names = ", ".join(public["matches"])
    if names:
        # 값이 공개되어 누구나 심을 수 있으므로 일치해도 확정하지 않는다.
        details["outcome"] = "public_match"
        evidence = [f"{names}의 공개 워터마크와 일치하는 신호가 있습니다. "
                    "공개된 값이라 다른 사람이 넣었을 수도 있습니다."]
        return DetectorResult(detector="watermark", status="ok", details=details,
                              evidence=evidence + stealth_evidence)

    if stealth:
        details["outcome"] = "stealth_match"
        return DetectorResult(detector="watermark", status="ok", details=details,
                              evidence=stealth_evidence)

    # 등록 기준 일치까지 확인한 뒤에만 보정하므로 기존 일치 결과는 그대로 유지한다.
    candidates = []
    if len(spectra) >= 4:
        observed = set(np.flatnonzero(peaks(spectra)).tolist())
        matches = {key: len(observed & bins) for key, bins in profiles.items()}
        candidates = [key for key, count in matches.items()
                      if count >= 4 and count >= 0.65 * len(profiles[key])]
        details.update(peak_count=len(observed), matches=matches, candidates=candidates)

    if not candidates:
        try:
            corrected = find_public_watermarks(data, corrected=True)
        except (OSError, ValueError, SyntaxError, OverflowError, RuntimeError):
            return DetectorResult(detector="watermark", status="error",
                                  error="픽셀 또는 로컬 기준 파일을 읽지 못했습니다.")
        details["corrected_watermark"] = corrected
        if corrected["matches"]:
            details["outcome"] = "public_match"
            names = ", ".join(corrected["matches"])
            evidence = [f"저주파 보정 후 {names}의 공개 워터마크와 일치하는 신호가 있습니다. "
                        "공개된 값이라 다른 사람이 넣었을 수도 있으며 출처는 미확정입니다."]
            return DetectorResult(detector="watermark", status="ok", details=details,
                                  evidence=evidence)

    # 찾지 못한 것은 워터마크가 없다는 뜻이 아니므로 확인한 범위를 함께 적는다.
    missing = f"공개 워터마크({', '.join(PATTERNS)})를 찾지 못했습니다."
    if len(spectra) < 4:
        details["outcome"] = "insufficient_signal"
        evidence = [missing, "분석 가능한 질감이 부족해 제거 흔적은 판단할 수 없습니다."]
    else:
        # 같은 좌표의 반복 피크가 충분히 겹쳐야 출처 후보로 제시한다.
        if candidates:
            details["outcome"] = "profile_match"
            evidence = [f"{', '.join(candidates)} 기준 패턴과 유사합니다. 출처는 미확정입니다."]
        else:
            details["outcome"] = "not_detected" if profiles else "no_profile"
            evidence = [missing, f"{', '.join(profiles)} 기준 패턴과 일치하지 않습니다." if profiles else
                        "해상도에 맞는 기준이 없어 GPT·Gemini 출처를 비교하지 못했습니다."]
            if len(observed) >= 4:
                evidence.append("반복 주파수가 있으나 워터마크 여부는 불명확합니다.")
            # 미등록 상태에서는 이상 징후만 보고하고 제거 의심으로 분류하지 않는다.
            trace = removal(spectra, profiles)
            details["removal"] = trace
            evidence.append({
                "suspected": "기준 대역에 결손이 있어 제거가 의심되지만 일반 편집도 가능합니다.",
                "spectral_anomaly": "주파수 결손이 있으나 제거 여부는 판단할 수 없습니다.",
                "no_evidence": "뚜렷한 선택적 주파수 손실을 찾지 못했습니다.",
            }[trace["status"]])
    return DetectorResult(detector="watermark", status="ok", details=details, evidence=evidence)
