"""분석 요청과 결과 리포트의 데이터 형식(DESIGN 5절).

MCP 서버, 웹 API, 파이프라인이 모두 이 형식을 함께 쓴다.
"""

from .report import (
    AiUsage,
    Basis,
    C2paResult,
    Confirmation,
    DetectorResult,
    EditingTool,
    EvidenceReport,
    ExternalCheck,
    FileInfo,
    GenerationInfo,
    Mode,
)
from .request import AnalysisRequest

__all__ = [
    "AiUsage",
    "AnalysisRequest",
    "Basis",
    "C2paResult",
    "Confirmation",
    "DetectorResult",
    "EditingTool",
    "EvidenceReport",
    "ExternalCheck",
    "FileInfo",
    "GenerationInfo",
    "Mode",
]
