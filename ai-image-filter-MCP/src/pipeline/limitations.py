"""결과와 함께 알려야 하는 한계 안내 문구(DESIGN 4.6)와 조건별 선택."""

from src.schemas import Confirmation, FileInfo

# 신뢰할 수 있는 서명이 없는 근거로 확정했을 때
UNTRUSTED_BASIS = (
    "파일에 남은 AI 사용 기록으로 확정했습니다. "
    "이 기록은 신뢰할 수 있는 서명으로 보호되지 않아 꾸며 넣었을 가능성이 있습니다."
)
# 2계층까지 진행했을 때(두 문구를 함께 쓴다)
NO_RECORD = (
    "파일 정보에서 AI 사용 기록을 찾지 못했습니다. "
    "재저장이나 캡처 과정에서 지워졌을 수 있으며, AI 이미지가 아니라는 증거는 아닙니다."
)
WATERMARK_LIMITATION = (
    "로컬 워터마크 검사는 참고용이며 오탐과 미탐이 있을 수 있습니다. "
    "AI 사용 여부를 판정하는 확률은 제공하지 않습니다."
)
# 파일 정보에서 발견한 조건
AI_EDITING_TOOL = (
    "AI 기능이 있는 편집 도구를 거친 이미지입니다. AI 기능을 실제로 썼는지는 알 수 없습니다."
)
C2PA_INVALID = "출처 정보(C2PA)가 손상되었거나 변조되어 근거로 쓰지 않았습니다."
C2PA_EXPIRED = "출처 정보(C2PA)의 서명 인증서가 만료되어 서명을 확인할 수 없었습니다."
C2PA_REMOTE = "출처 정보(C2PA)가 이미지 밖에 있어 내려받아 확인하지 않았습니다."
# C2PA 상태별로 붙이는 문구
_C2PA_MESSAGES = {"invalid": C2PA_INVALID, "expired": C2PA_EXPIRED, "remote": C2PA_REMOTE}
# 아직 연결되지 않은 두 탐지기의 한계
ENGINE_DISABLED = "이 환경에서는 AI 모델과 AI 재생성 흔적 분석을 지원하지 않습니다."


def select_limitations(file_info: FileInfo, confirmation: Confirmation | None) -> list[str]:
    """파일 정보와 확정 결과를 받아 해당하는 안내 문구 목록을 돌려준다."""
    messages: list[str] = []

    # 판정 상태에 따른 문구: 확정이면 근거의 신뢰 수준, 아니면 2계층의 한계를 알린다.
    if confirmation is None:
        messages += [NO_RECORD, WATERMARK_LIMITATION]
    elif confirmation.basis != "signed_trusted":
        messages.append(UNTRUSTED_BASIS)

    # 파일에서 발견한 사항은 확정 여부와 관계없이 알린다.
    if any(tool.has_ai_features for tool in file_info.editing_tools):
        messages.append(AI_EDITING_TOOL)
    if file_info.c2pa.status in _C2PA_MESSAGES:
        messages.append(_C2PA_MESSAGES[file_info.c2pa.status])

    # 확정하면 엔진을 쓰지 않으므로, 엔진 안내는 2계층으로 갈 때만 넣는다.
    if confirmation is None:
        messages.append(ENGINE_DISABLED)
    return messages
