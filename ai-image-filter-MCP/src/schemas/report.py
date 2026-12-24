"""분석 결과 리포트 형식.

1계층(파일 정보)에서 AI 사용 기록을 찾으면 confirmed로 끝나고,
찾지 못하면 2계층 탐지기 결과를 담아 needs_judgment로 에이전트에게 넘긴다.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

# 서버를 실행하는 방식
Mode = Literal["local", "remote", "web"]
# AI를 어떻게 썼는가. unspecified는 생성인지 편집인지 구분할 수 없는 경우
AiUsage = Literal["generated", "edited", "unspecified"]
# 확정 근거의 종류. 신뢰 목록의 서명 > 그 밖의 유효한 서명 > 서명 없음 순으로 믿을 만하다
Basis = Literal["signed_trusted", "signed_untrusted", "unsigned"]


class C2paResult(BaseModel):
    """C2PA 출처 정보와 서명 검증 결과."""

    # trusted: 신뢰 목록의 서명자 / valid: 서명은 유효하지만 신뢰 목록에 없음
    # expired: 서명 인증서가 만료되어 서명을 확인할 수 없음(서명 없는 기록으로 취급)
    # invalid: 검증 실패(내용을 근거로 쓰지 않음) / not_found: 출처 정보 없음
    # remote: 출처 정보가 이미지 밖에 있어 확인하지 않음
    status: Literal["trusted", "valid", "expired", "invalid", "not_found", "remote"]
    declares_ai: bool = False
    digital_source_types: list[str] = []
    actions: list[str] = []
    signer: str | None = None
    claim_generator: str | None = None
    signed_at: str | None = None


class GenerationInfo(BaseModel):
    """파일에 남은 AI 생성 기록 한 건(프롬프트, 워크플로, 도구 이름)."""

    tool: str | None = None  # 예: ComfyUI
    model: str | None = None
    prompt: str | None = None  # 길이를 제한해서 담는다
    negative_prompt: str | None = None
    prompt_truncated: bool = False
    source_field: str  # 어느 필드에서 찾았는지. 예: png:parameters


class EditingTool(BaseModel):
    """파일에 이름이 남은 편집 도구. 이름만으로는 AI 사용을 확정하지 않는다."""

    name: str
    has_ai_features: bool
    source_field: str  # 예: exif:Software


class FileInfo(BaseModel):
    """1계층에서 확인한 파일 정보 전체."""

    c2pa: C2paResult
    generation: list[GenerationInfo] = []
    editing_tools: list[EditingTool] = []
    evidence: list[str] = []  # 사람이 읽을 수 있는 근거


class Confirmation(BaseModel):
    """1계층에서 확정했을 때의 결론과 근거의 종류."""

    ai_usage: AiUsage
    basis: Basis


class DetectorResult(BaseModel):
    """2계층 탐지기 하나의 결과."""

    detector: Literal["watermark", "ai_model", "regeneration"]
    status: Literal["ok", "skipped", "error"]
    # engine_disabled: 엔진이나 탐지기가 꺼짐 / consent_required: 외부 전송 동의가 없음
    # unsupported_size: 이미지가 너무 작음
    skip_reason: Literal["engine_disabled", "consent_required", "unsupported_size"] | None = None
    # 의미는 탐지기마다 다르다(DESIGN 4.2). 알 수 없으면 0이 아니라 None
    probability: float | None = Field(default=None, ge=0, le=1)
    calibrated: bool = False  # 실제 정확도에 맞춰 보정한 확률인가
    evidence: list[str] = []
    details: dict[str, Any] = {}  # 예: 분류·주파수·유사도 점수, 비트 일치율
    error: str | None = None


class ExternalCheck(BaseModel):
    """사용자가 원할 때 직접 확인할 수 있는 외부 사이트."""

    service: Literal["synthid_detector"] = "synthid_detector"
    url: str = "https://synthid.com/"
    notice: str


class EvidenceReport(BaseModel):
    """에이전트와 웹 화면에 돌려주는 최종 리포트."""

    schema_version: str = "0.5"
    mode: Mode
    status: Literal["confirmed", "needs_judgment"]
    confirmation: Confirmation | None = None
    file_info: FileInfo
    detectors: list[DetectorResult] = []
    optional_checks: list[ExternalCheck] = []
    limitations: list[str] = []
    agent_guidance: list[str] = []

    @model_validator(mode="after")
    def check_layers(self) -> "EvidenceReport":
        """상태와 내용이 서로 맞는지 확인한다.

        확정이면 근거만 있고 2계층 결과는 없어야 하며,
        확정이 아니면 실행하지 못한 것까지 포함해 세 탐지기가 모두 있어야 한다.
        """
        if self.status == "confirmed":
            if self.confirmation is None or self.detectors or self.optional_checks:
                raise ValueError("확정이면 근거가 있어야 하고 2계층 결과는 없어야 합니다.")
        elif self.confirmation is not None or sorted(d.detector for d in self.detectors) != [
            "ai_model",
            "regeneration",
            "watermark",
        ]:
            raise ValueError("확정이 아니면 세 탐지기 결과를 모두 담아야 합니다.")
        return self
