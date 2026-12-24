"""분석할 이미지를 원본 바이트로 가져오고 안전한 입력인지 검사한다(DESIGN 4, 9절).

다시 인코딩하면 EXIF, C2PA, 프롬프트가 사라지므로 바이트를 바꾸지 않는다.
오류 메시지는 사용자에게 그대로 보이므로 로컬 경로나 내부 예외 문자열을 담지 않는다.
"""

import base64
import io
import re
import stat
from pathlib import Path

from PIL import Image

from src.schemas import AnalysisRequest, Mode

# 받는 이미지의 최대 크기(20 MiB)와 최대 픽셀 수
MAX_BYTES = 20 * 1024 * 1024
MAX_PIXELS = 50_000_000
# MAX_BYTES를 base64로 옮겼을 때의 길이(3바이트가 4글자)
MAX_BASE64_LENGTH = (MAX_BYTES + 2) // 3 * 4

# 허용하는 data URL 접두어
_DATA_URL_PREFIX = re.compile(r"data:image/[a-z0-9.+-]{1,40};base64,", re.IGNORECASE)
# MIME별로 Pillow가 열 수 있게 허용할 형식. MPO(스마트폰 JPEG)는 JPEG 해석기가 처리한다.
# PNG는 헤더를 직접 읽으므로 여기에 없다.
_PILLOW_FORMATS = {"image/jpeg": ("JPEG",), "image/webp": ("WEBP",)}

_TOO_LARGE = "이미지가 20 MiB를 넘어 분석할 수 없습니다."
_TOO_MANY_PIXELS = "이미지의 픽셀 수가 5천만을 넘어 분석할 수 없습니다."
_BAD_BASE64 = "base64 형식이 올바르지 않습니다."
_UNREADABLE = "이미지 파일을 열 수 없습니다. 손상된 파일인지 확인하세요."


class InputError(ValueError):
    """분석할 수 없는 입력. 메시지는 사용자에게 보여 줄 수 있는 한국어다."""


def load_bytes(request: AnalysisRequest, mode: Mode) -> bytes:
    """요청과 실행 모드를 받아 이미지의 원본 바이트를 돌려준다.

    가져올 수 없는 입력이면 InputError를 낸다. 내용 검사는 inspect_image가 한다.
    """
    # 서버가 임의의 주소에 접속하는 문제(SSRF)를 막는 장치가 생기기 전에는 URL을 받지 않는다.
    if request.image_url is not None:
        raise InputError("URL 입력은 아직 지원하지 않습니다.")

    # 경로 입력은 서버의 파일을 읽으므로 사용자 PC에서 실행하는 local 모드에서만 허용한다.
    if request.image_path is not None:
        if mode != "local":
            raise InputError("파일 경로 입력은 local 모드에서만 사용할 수 있습니다.")
        return _read_file(request.image_path)

    return _decode_base64(request.image_base64 or "")


def _decode_base64(text: str) -> bytes:
    """base64 문자열(data URL 접두어 허용)을 받아 바이트로 바꾼다."""
    # 접두어가 있으면 떼어 낸다. 이미지가 아닌 data URL은 뒤의 디코딩에서 거부된다.
    prefix = _DATA_URL_PREFIX.match(text)
    start = prefix.end() if prefix else 0

    # 큰 입력을 디코딩해 메모리를 쓰기 전에 길이로 먼저 거른다.
    if len(text) - start > MAX_BASE64_LENGTH:
        raise InputError(_TOO_LARGE)

    # validate=True는 base64가 아닌 글자를 조용히 버리지 않고 오류로 처리한다.
    try:
        return base64.b64decode(text[start:], validate=True)
    except ValueError:
        raise InputError(_BAD_BASE64) from None


def _read_file(path_text: str) -> bytes:
    """로컬 경로를 받아 일반 파일이고 크기가 제한 안이면 내용을 돌려준다."""
    try:
        path = Path(path_text)
        # 폴더나 장치 파일은 읽지 않고, 큰 파일은 열기 전에 거른다.
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise InputError("일반 파일만 분석할 수 있습니다.")
        if info.st_size > MAX_BYTES:
            raise InputError(_TOO_LARGE)
        # 확인한 뒤 파일이 커질 수 있으므로 읽는 양도 제한한다(초과분은 뒤에서 거부된다).
        with path.open("rb") as file:
            return file.read(MAX_BYTES + 1)
    except InputError:
        raise
    except (OSError, ValueError):  # 없는 파일, 권한 없음, 잘못된 경로 문자
        raise InputError("파일을 읽을 수 없습니다. 경로와 권한을 확인하세요.") from None


def inspect_image(data: bytes) -> str:
    """원본 바이트의 크기, 형식, 픽셀 수를 검사하고 MIME 형식을 돌려준다.

    조건에 맞지 않으면 InputError를 낸다.
    """
    # 크기를 가장 먼저 확인해 큰 입력을 해석하지 않는다.
    if len(data) > MAX_BYTES:
        raise InputError(_TOO_LARGE)

    # 확장자나 접두어는 속일 수 있으므로 파일 내용으로 형식을 정한다.
    mime = _sniff_mime(data)
    if mime is None:
        raise InputError("JPEG, PNG, WebP 이미지만 분석할 수 있습니다.")

    # 어느 방법이든 헤더만 읽어 크기를 알아내며 픽셀은 디코딩하지 않는다.
    try:
        if mime == "image/png":
            width, height = _png_size(data)
        else:
            with Image.open(io.BytesIO(data), formats=_PILLOW_FORMATS[mime]) as image:
                width, height = image.size
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        # Pillow 자체 상한에 먼저 걸린 경우. 경고는 실행 설정에 따라 예외가 된다.
        raise InputError(_TOO_MANY_PIXELS) from None
    except Exception:  # 손상된 파일은 여러 종류의 예외를 낼 수 있다.
        raise InputError(_UNREADABLE) from None

    # Pillow의 전역 상한보다 낮은 이 서버의 상한을 적용한다.
    if width * height > MAX_PIXELS:
        raise InputError(_TOO_MANY_PIXELS)
    return mime


def _png_size(data: bytes) -> tuple[int, int]:
    """PNG의 첫 청크(IHDR)에서 (너비, 높이)를 읽는다. 헤더가 잘못됐으면 ValueError.

    Pillow는 압축을 풀면 1 MiB가 넘는 텍스트가 든 PNG를 열지 않는다. 큰 ComfyUI
    워크플로가 든 정상 이미지를 거부하지 않도록 헤더를 직접 읽는다.
    """
    # 시그니처(8) + 길이(4) 뒤에 종류(4), 너비(4), 높이(4)가 온다. IHDR 본문은 항상 13바이트다.
    if len(data) < 33 or data[8:16] != b"\x00\x00\x00\x0dIHDR":
        raise ValueError("IHDR 청크가 없습니다.")
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    # 크기가 0인 PNG는 규격에 맞지 않는다.
    if width == 0 or height == 0:
        raise ValueError("이미지 크기가 0입니다.")
    return width, height


def _sniff_mime(data: bytes) -> str | None:
    """파일 시작 바이트를 보고 MIME을 돌려준다. 지원하지 않는 형식이면 None."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    # WebP는 RIFF 컨테이너이며 8번째 바이트부터 형식 이름이 있다.
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None
