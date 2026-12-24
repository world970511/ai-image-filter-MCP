"""이미지에서 꺼낸 문자열을 안전하게 정리하는 도구.

EXIF, 프롬프트, C2PA의 문자열은 이미지를 만든 사람이 마음대로 넣을 수 있다.
응답에 담기 전에 길이를 제한하고 제어 문자를 지운다(DESIGN 9절).
"""

import unicodedata

# 도구 이름, 서명자처럼 짧은 값의 최대 길이
SHORT_TEXT_LIMIT = 200
# 생성 프롬프트의 최대 길이
PROMPT_LIMIT = 2000


def clean_text(value: object, limit: int = SHORT_TEXT_LIMIT) -> tuple[str, bool]:
    """문자열을 정리해 (정리한 문자열, 잘렸는지 여부)를 돌려준다."""
    # 아주 긴 입력을 한 글자씩 검사하지 않도록 먼저 넉넉하게 자른다.
    original = str(value)
    text = original[: limit * 4]

    # 줄바꿈과 탭은 남기고, 제어 문자(Cc)·보이지 않는 서식 문자(Cf)·
    # 깨진 문자(Cs)를 지운다. 서식 문자는 글자를 숨기거나 순서를 뒤집는 데 쓰일 수 있다.
    text = "".join(
        ch for ch in text if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf", "Cs")
    ).strip()

    # 앞에서 미리 자른 경우도 잘린 것으로 표시한다.
    truncated = len(text) > limit or len(original) > limit * 4
    return text[:limit], truncated
