"""분석의 전체 순서를 실행하고 EvidenceReport를 조립한다.

입력 가져오기 → 입력 검사 → 1계층 확인 → (확정이 아니면) 2계층 → 안내 문구 순서다.
MCP 서버와 웹 API는 모두 이 모듈을 호출한다.
"""

from src.adapters.detection_engine import detect_watermark
from src.schemas import (
    AnalysisRequest,
    Confirmation,
    DetectorResult,
    EvidenceReport,
    ExternalCheck,
    Mode,
)

from .file_info import inspect_file_info
from .limitations import select_limitations
from .loader import inspect_image, load_bytes

# 사용자가 원할 때만 쓰는 외부 사이트 안내. 업로드 전에 전송 사실을 알려야 한다.
SYNTHID_NOTICE = "원하면 직접 확인할 수 있습니다. 이미지가 Google로 전송됩니다."

# 확정했을 때의 에이전트 안내
GUIDE_CONFIRMED = "AI 사용 기록이 발견되었다고 안내하고 자료를 다시 요청하세요."
GUIDE_UNTRUSTED = "이 기록은 정확하지 않을 수 있다는 점도 함께 알리세요."
GUIDE_RESUBMIT = (
    "편집하지 않은 원본 파일이나 추가 사진을 요청하세요. "
    "메신저로 보내면 파일 정보가 지워질 수 있으므로 원본 파일로 받으세요."
)
# 확정하지 못했을 때의 에이전트 안내
GUIDE_NEEDS_JUDGMENT = (
    "AI 이미지로 단정하지 말고, 필요하면 원본 파일이나 추가 사진을 요청하세요."
)


def analyze_bytes(data: bytes, mode: Mode, trust_anchors_pem: str | None = None) -> EvidenceReport:
    """이미지 원본 바이트, 실행 모드, 신뢰 앵커(PEM)를 받아 분석 리포트를 돌려준다.

    분석할 수 없는 이미지면 InputError를 낸다. 이미지는 저장하지 않는다.
    """
    # 검사를 통과한 입력만 해석한다.
    mime_type = inspect_image(data)
    file_info, confirmation = inspect_file_info(data, mime_type, trust_anchors_pem)

    # AI 사용 기록이 있으면 탐지기와 외부 사이트 안내 없이 끝낸다.
    detectors: list[DetectorResult] = []
    optional_checks: list[ExternalCheck] = []
    if confirmation is None:
        detectors = _run_detectors(data)
        optional_checks = [ExternalCheck(notice=SYNTHID_NOTICE)]

    return EvidenceReport(
        mode=mode,
        status="needs_judgment" if confirmation is None else "confirmed",
        confirmation=confirmation,
        file_info=file_info,
        detectors=detectors,
        optional_checks=optional_checks,
        limitations=select_limitations(file_info, confirmation),
        agent_guidance=_guidance(confirmation),
    )


def analyze_request(
    request: AnalysisRequest, mode: Mode, trust_anchors_pem: str | None = None
) -> EvidenceReport:
    """분석 요청(base64 또는 경로)을 원본 바이트로 바꿔 분석 리포트를 돌려준다."""
    return analyze_bytes(load_bytes(request, mode), mode, trust_anchors_pem)


def _run_detectors(data: bytes) -> list[DetectorResult]:
    """원본 바이트로 로컬 워터마크를 검사하고 세 탐지기 결과를 반환한다."""
    # 아직 연결되지 않은 AI 모델과 재생성 흔적 탐지기는 건너뛴다.
    return [
        detect_watermark(data),
        DetectorResult(detector="ai_model", status="skipped", skip_reason="engine_disabled"),
        DetectorResult(detector="regeneration", status="skipped", skip_reason="engine_disabled"),
    ]


def _guidance(confirmation: Confirmation | None) -> list[str]:
    """확정 결과를 받아 에이전트에게 권하는 후속 조치 문장을 돌려준다(DESIGN 4.5)."""
    if confirmation is None:
        return [GUIDE_NEEDS_JUDGMENT]

    # 신뢰 서명이 아니면 기록 자체가 틀릴 수 있음을 함께 알리게 한다.
    messages = [GUIDE_CONFIRMED]
    if confirmation.basis != "signed_trusted":
        messages.append(GUIDE_UNTRUSTED)
    messages.append(GUIDE_RESUBMIT)
    return messages
