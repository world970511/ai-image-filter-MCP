"""파일에 남은 도구 이름이 알려진 편집 도구인지 판별한다.

편집 도구 이름은 AI 사용을 확정하는 근거가 아니다. 목록은 초안이다.
"""

import re

from src.schemas import EditingTool

# (표준 이름, 이름을 찾는 정규식, AI 기능 유무)
_EDITORS: tuple[tuple[str, str, bool], ...] = (
    ("Adobe Photoshop", r"photoshop", True),
    ("Adobe Lightroom", r"lightroom", True),
    ("Canva", r"canva", True),
    ("Luminar", r"luminar", True),
    ("Topaz", r"topaz", True),
    ("Picsart", r"picsart", True),
    ("Pixelmator", r"pixelmator(?:\s+pro)?", True),
    ("Capture One", r"capture one", True),
    ("Google Photos", r"google photos", True),
    ("GIMP", r"gimp", False),
    ("Paint.NET", r"paint\.net", False),
    ("Affinity Photo", r"affinity photo", False),
    ("Krita", r"krita", False),
    ("darktable", r"darktable", False),
    ("PhotoScape", r"photoscape(?:\s*x)?", False),
)


def word_pattern(pattern: str) -> re.Pattern[str]:
    """정규식을 받아, 다른 단어의 일부에는 걸리지 않는 대소문자 무시 패턴을 만든다."""
    # 앞뒤가 영문자가 아니어야 한다. 버전 숫자는 붙어 있어도 되므로 뒤의 숫자는 허용한다.
    return re.compile(rf"(?<![a-z0-9])(?:{pattern})(?![a-z])", re.IGNORECASE)


# 호출할 때마다 컴파일하지 않도록 미리 만들어 둔다.
_COMPILED = tuple((name, word_pattern(p), has_ai) for name, p, has_ai in _EDITORS)


def match_editing_tool(name: str, source_field: str) -> EditingTool | None:
    """도구 이름 필드의 값을 받아 알려진 편집 도구면 EditingTool, 아니면 None을 돌려준다.

    결과의 name은 파일의 문자열이 아니라 목록의 표준 이름이다.
    """
    # 지나치게 긴 값은 도구 이름 필드로 보기 어려우므로 앞부분만 본다.
    value = str(name)[:1000]

    # 목록 순서대로 처음 맞는 도구를 쓴다.
    for canonical, pattern, has_ai in _COMPILED:
        if pattern.search(value):
            return EditingTool(name=canonical, has_ai_features=has_ai, source_field=source_field)
    return None
