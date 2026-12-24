"""저장소에 포함된 C2PA 공식 신뢰 목록을 읽는다.

목록은 trust/ 폴더에 있으며 GitHub Actions가 scripts/update_trust_list.py로 갱신한다.
실행 중에는 내려받지 않는다. 출처와 갱신 정보는 trust/SOURCE.json에 있다.
"""

from functools import lru_cache
from pathlib import Path

# 신뢰 목록 파일(발급 기관 인증서 모음, PEM 형식)
OFFICIAL_LIST_PATH = Path(__file__).parent / "trust" / "C2PA-TRUST-LIST.pem"


@lru_cache(maxsize=1)
def load_official_anchors() -> str:
    """공식 신뢰 목록의 PEM 문자열을 돌려준다. 파일이 없으면 FileNotFoundError를 낸다.

    목록이 빠진 채 배포되면 모든 서명이 조용히 '신뢰 안 됨'이 되므로 오류를 숨기지 않는다.
    """
    # 이미지마다 파일을 다시 읽지 않도록 한 번 읽은 내용을 기억해 둔다.
    return OFFICIAL_LIST_PATH.read_text(encoding="utf-8")
