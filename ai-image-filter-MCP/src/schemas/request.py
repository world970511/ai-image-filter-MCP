"""분석 요청 형식."""

from pydantic import BaseModel, model_validator


class AnalysisRequest(BaseModel):
    """분석할 이미지 하나와 처리 옵션.

    이미지는 base64, URL, 로컬 경로 중 정확히 하나로 받는다.
    로컬 경로를 local 모드에서만 허용하는 검사는 파이프라인이 한다.
    """

    image_base64: str | None = None
    image_url: str | None = None
    image_path: str | None = None
    # 사용자가 안내를 읽고 외부 엔진 서버로 전송하는 데 동의했는가 (2계층에서 사용)
    allow_remote_processing: bool = False

    @model_validator(mode="after")
    def check_single_input(self) -> "AnalysisRequest":
        """입력이 없거나 둘 이상이면 어떤 이미지를 볼지 알 수 없으므로 거부한다."""
        given = [v for v in (self.image_base64, self.image_url, self.image_path) if v is not None]
        if len(given) != 1:
            raise ValueError("이미지는 base64, URL, 경로 중 하나만 입력해야 합니다.")
        return self
