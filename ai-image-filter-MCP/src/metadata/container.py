"""이미지 바이트에서 메타데이터 원시 값(EXIF, XMP, PNG 텍스트)을 꺼낸다.

값을 해석하거나 판별하지 않고 꺼내기만 한다. 픽셀은 디코딩하지 않으며,
손상된 항목은 예외를 내지 않고 건너뛴다.
"""

import io
import zlib
from dataclasses import dataclass, field

from PIL import Image

# PNG 파일의 고정 시작 바이트
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# 텍스트 청크 하나와 전체의 크기 상한(압축 폭탄 방지)
CHUNK_TEXT_LIMIT = 8 * 1024 * 1024
TOTAL_TEXT_LIMIT = 16 * 1024 * 1024
# 작업 그래프가 들어갈 수 있는 EXIF 칸 하나의 글자 수 상한(칸 4개를 합쳐 16 MiB)
EXIF_TEXT_LIMIT = 4 * 1024 * 1024
# PNG에서 XMP를 담는 iTXt 키워드
PNG_XMP_KEYWORD = "XML:com.adobe.xmp"

# EXIF 태그 번호
_TAG_SOFTWARE = 0x0131
_TAG_EXIF_IFD = 0x8769
_TAG_GPS_IFD = 0x8825
_TAG_USER_COMMENT = 0x9286
# ComfyUI가 WebP에 기록을 넣는 칸. 원래는 카메라 정보나 설명이 들어간다.
# 'prompt'는 Model에, 나머지는 Make부터 번호를 하나씩 줄여 가며 넣는다.
_GRAPH_TAGS = {
    0x0110: "Model",
    0x010F: "Make",
    0x010E: "ImageDescription",
    0x010D: "DocumentName",
}
# 기기를 특정할 수 있는 일련번호 태그(본체, 렌즈, DNG 카메라)
_SERIAL_TAGS = (0xA431, 0xA435, 0xC62F)

# MIME별로 Pillow에 허용할 형식(PNG는 청크를 직접 읽으므로 제외)
_PILLOW_FORMATS = {"image/jpeg": ("JPEG", "MPO"), "image/webp": ("WEBP",)}


@dataclass
class RawMetadata:
    """파일에서 꺼낸 정리 전의 값 모음. 문자열은 신뢰할 수 없는 입력이다."""

    exif_software: str | None = None
    exif_user_comment: bytes | str | None = None
    exif_texts: list[tuple[str, str]] = field(default_factory=list)  # (태그 이름, 본문)
    has_gps: bool = False
    has_serial: bool = False
    xmp: bytes | None = None
    png_texts: list[tuple[str, str]] = field(default_factory=list)  # (키워드, 본문)
    has_any: bool = False


def read_metadata(data: bytes, mime_type: str) -> RawMetadata:
    """원본 바이트와 MIME을 받아 RawMetadata를 돌려준다. 지원하지 않는 형식이면 빈 값이다."""
    raw = RawMetadata()

    # PNG는 Pillow가 EXIF를 읽을 때 픽셀을 디코딩할 수 있어 청크를 직접 순회한다.
    if mime_type == "image/png":
        _read_png(data, raw)
    elif mime_type in _PILLOW_FORMATS:
        _read_with_pillow(data, _PILLOW_FORMATS[mime_type], raw)
    return raw


def _read_with_pillow(data: bytes, formats: tuple[str, ...], raw: RawMetadata) -> None:
    """JPEG·WebP를 헤더만 열어 EXIF와 XMP를 raw에 채운다."""
    try:
        # open은 헤더만 읽으며 픽셀은 디코딩하지 않는다.
        with Image.open(io.BytesIO(data), formats=formats) as img:
            xmp = img.info.get("xmp")
            # EXIF가 깨져도 XMP는 살릴 수 있도록 XMP를 먼저 담는다.
            if xmp:
                raw.xmp = xmp.encode("utf-8") if isinstance(xmp, str) else bytes(xmp)
                raw.has_any = True
            if img.info.get("exif"):
                raw.has_any = True
            _read_exif(img.getexif(), raw)
    except Exception:  # 손상된 파일은 어떤 예외든 낼 수 있으므로 읽은 데까지만 쓴다.
        return


def _read_exif(exif: Image.Exif, raw: RawMetadata) -> None:
    """Pillow Exif 객체에서 판별에 필요한 태그와 민감 정보의 존재 여부를 raw에 채운다."""
    # 태그가 하나라도 있으면 메타데이터가 있는 파일이다.
    if len(exif):
        raw.has_any = True

    # 기본 IFD: 소프트웨어 이름. 항목마다 따로 감싸 하나가 깨져도 나머지를 읽는다.
    try:
        software = exif.get(_TAG_SOFTWARE)
        if isinstance(software, bytes):
            software = software.decode("utf-8", errors="replace")
        if isinstance(software, str):
            raw.exif_software = software.rstrip("\x00")
    except Exception:
        pass

    # 기본 IFD: ComfyUI가 작업 그래프를 넣는 칸
    for tag, name in _GRAPH_TAGS.items():
        try:
            text = exif.get(tag)
            if isinstance(text, bytes):
                text = text.decode("utf-8", errors="replace")
            if isinstance(text, str) and len(text) <= EXIF_TEXT_LIMIT:
                raw.exif_texts.append((name, text.rstrip("\x00")))
        except Exception:
            continue

    # Exif IFD: 사용자 설명(WebUI가 프롬프트를 넣는 곳)과 일련번호
    sub: dict = {}
    try:
        sub = exif.get_ifd(_TAG_EXIF_IFD)
    except Exception:
        pass
    comment = sub.get(_TAG_USER_COMMENT, exif.get(_TAG_USER_COMMENT))
    if isinstance(comment, (bytes, str)):
        raw.exif_user_comment = comment

    # 일련번호와 GPS는 값을 보관하지 않고 있는지만 기록한다.
    raw.has_serial = any(tag in sub or tag in exif for tag in _SERIAL_TAGS)
    try:
        raw.has_gps = bool(exif.get_ifd(_TAG_GPS_IFD))
    except Exception:
        pass


def _read_png(data: bytes, raw: RawMetadata) -> None:
    """PNG 청크를 끝까지 순회해 텍스트, XMP, eXIf를 raw에 채운다."""
    if not data.startswith(PNG_SIGNATURE):
        return

    # 압축을 풀었다가 버린 양도 합계에서 빼서, 작은 폭탄을 반복해 넣는 공격을 막는다.
    remaining = TOTAL_TEXT_LIMIT
    pos = len(PNG_SIGNATURE)

    # 청크 구조: 길이(4) + 종류(4) + 본문 + CRC(4). IDAT 뒤의 청크도 읽는다.
    while pos + 8 <= len(data):
        length = int.from_bytes(data[pos : pos + 4], "big")
        kind = data[pos + 4 : pos + 8]
        start = pos + 8
        end = start + length
        # 길이가 파일을 넘으면 잘린 파일이므로 멈춘다.
        if end > len(data) or kind == b"IEND":
            break
        pos = end + 4

        if kind == b"eXIf":
            # EXIF 블록만 따로 해석하므로 픽셀을 건드리지 않는다.
            raw.has_any = True
            try:
                exif = Image.Exif()
                exif.load(data[start:end])
                _read_exif(exif, raw)
            except Exception:
                pass
        elif kind in (b"tEXt", b"zTXt", b"iTXt"):
            # 읽지 못하더라도 텍스트 청크가 있다는 사실은 남긴다.
            raw.has_any = True
            if remaining <= 0:
                continue
            keyword, text, used = _read_text_chunk(
                kind, data[start:end], min(CHUNK_TEXT_LIMIT, remaining)
            )
            remaining -= used
            if text is None:
                continue
            # XMP는 XML 해석용 바이트로, 나머지는 키워드와 본문 쌍으로 담는다.
            if kind == b"iTXt" and keyword == PNG_XMP_KEYWORD:
                raw.xmp = text.encode("utf-8")
            else:
                raw.png_texts.append((keyword, text))


def _read_text_chunk(kind: bytes, body: bytes, limit: int) -> tuple[str, str | None, int]:
    """텍스트 청크 본문을 (키워드, 본문 또는 None, 사용한 바이트 수)로 해석한다.

    본문이 상한을 넘거나 형식이 깨졌으면 본문은 None이다.
    """
    # 모든 텍스트 청크는 '키워드\0'으로 시작한다.
    key, sep, rest = body.partition(b"\x00")
    if not sep:
        return "", None, 0
    keyword = key.decode("latin-1")

    # 종류마다 압축 여부와 문자 인코딩이 다르다.
    compressed = False
    encoding = "latin-1"
    if kind == b"zTXt":
        # 압축 방식 1바이트(0 = zlib)만 지원한다.
        if rest[:1] != b"\x00":
            return keyword, None, 0
        compressed, rest = True, rest[1:]
    elif kind == b"iTXt":
        # 압축 여부(1) + 방식(1) + 언어\0 + 번역 키워드\0 + UTF-8 본문
        if len(rest) < 2 or (rest[0] == 1 and rest[1] != 0):
            return keyword, None, 0
        compressed = rest[0] == 1
        parts = rest[2:].split(b"\x00", 2)
        if len(parts) != 3:
            return keyword, None, 0
        rest, encoding = parts[2], "utf-8"

    if compressed:
        # 상한보다 1바이트 더 풀어 보아 초과 여부를 확인한다.
        stream = zlib.decompressobj()
        try:
            rest = stream.decompress(rest, limit + 1)
        except zlib.error:
            return keyword, None, 0
        # 상한 초과이거나 스트림이 중간에 끊긴 데이터는 쓰지 않는다.
        if len(rest) > limit or not stream.eof:
            return keyword, None, min(len(rest), limit)
    elif len(rest) > limit:
        return keyword, None, 0

    return keyword, rest.decode(encoding, errors="replace"), len(rest)
