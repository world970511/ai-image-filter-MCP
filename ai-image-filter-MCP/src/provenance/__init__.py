"""C2PA 서명 검증과 AI 선언 확인(DESIGN 4.1, 6.1)의 공개 인터페이스."""

from .c2pa_check import C2paFindings, verify_c2pa
from .trust_list import load_official_anchors

__all__ = ["C2paFindings", "load_official_anchors", "verify_c2pa"]
