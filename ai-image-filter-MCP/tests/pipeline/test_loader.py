"""입력 검사의 경계를 검증한다: 입력 개수, 모드, 크기, 픽셀 수, 형식, 손상."""

import base64
import io
import json
import zlib

import pytest
from PIL import Image, PngImagePlugin
from pydantic import ValidationError

from src.pipeline import InputError, analyze_bytes, analyze_request, loader
from src.schemas import AnalysisRequest


def image_bytes(fmt: str = "PNG", **options) -> bytes:
    """지정한 형식의 작은 이미지 바이트를 만든다."""
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, fmt, **options)
    return buffer.getvalue()


def png_of_size(width: int, height: int) -> bytes:
    """픽셀 데이터 없이 헤더에 적힌 크기만 큰 PNG를 만든다."""

    def chunk(kind: bytes, body: bytes) -> bytes:
        """PNG 청크 하나(길이, 종류, 본문, CRC)를 만든다."""
        crc = zlib.crc32(kind + body).to_bytes(4, "big")
        return len(body).to_bytes(4, "big") + kind + body + crc

    header = width.to_bytes(4, "big") + height.to_bytes(4, "big") + bytes([8, 2, 0, 0, 0])
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", b"") + chunk(b"IEND", b"")
    )


def request(data: bytes, prefix: str = "") -> AnalysisRequest:
    """바이트를 base64 요청으로 만든다."""
    return AnalysisRequest(image_base64=prefix + base64.b64encode(data).decode())


@pytest.mark.parametrize("inputs", [{}, {"image_base64": "AAAA", "image_path": "a.png"}])
def test_input_count(inputs):
    """입력이 0개이거나 2개면 요청을 만들 수 없다."""
    with pytest.raises(ValidationError):
        AnalysisRequest(**inputs)


@pytest.mark.parametrize("prefix", ["", "data:image/png;base64,", "DATA:IMAGE/JPEG;BASE64,"])
def test_base64_with_prefix(prefix):
    """data URL 접두어가 있어도 읽고, 형식은 접두어가 아닌 내용으로 정한다."""
    assert analyze_request(request(image_bytes(), prefix), "remote").status == "needs_judgment"


@pytest.mark.parametrize("text", ["@@@@", "abc", "AA AA", "가나다라", "data:text/plain;base64,AAAA"])
def test_bad_base64(text):
    """base64가 아니면 InputError다."""
    with pytest.raises(InputError, match="base64"):
        analyze_request(AnalysisRequest(image_base64=text), "local")


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_path_in_local_mode(tmp_path, fmt):
    """local 모드는 경로를 읽으며, 확장자가 내용과 달라도 내용으로 판단한다."""
    path = tmp_path / "picture.txt"
    path.write_bytes(image_bytes(fmt))

    report = analyze_request(AnalysisRequest(image_path=str(path)), "local")

    assert report.mode == "local"


@pytest.mark.parametrize("mode", ["remote", "web"])
def test_path_outside_local_mode(tmp_path, mode):
    """local이 아니면 있는 파일이라도 경로 입력을 거부한다."""
    path = tmp_path / "a.png"
    path.write_bytes(image_bytes())

    with pytest.raises(InputError, match="local"):
        analyze_request(AnalysisRequest(image_path=str(path)), mode)


@pytest.mark.parametrize("name", ["missing.png", "", "bad\x00name"])
def test_unreadable_path_hides_details(tmp_path, name):
    """없는 파일, 폴더, 잘못된 경로는 InputError이며 메시지에 경로가 없다."""
    with pytest.raises(InputError) as caught:
        analyze_request(AnalysisRequest(image_path=str(tmp_path / name)), "local")

    assert str(tmp_path) not in str(caught.value)


def test_url_is_not_supported():
    """URL 입력은 아직 받지 않는다."""
    with pytest.raises(InputError, match="URL"):
        analyze_request(AnalysisRequest(image_url="https://example.com/a.png"), "remote")


def test_byte_limit(tmp_path):
    """20 MiB를 넘으면 바이트, base64, 경로 모두 거부한다."""
    big = image_bytes() + bytes(loader.MAX_BYTES)
    path = tmp_path / "big.png"
    path.write_bytes(big)

    with pytest.raises(InputError, match="20 MiB"):
        analyze_bytes(big, "local")
    with pytest.raises(InputError, match="20 MiB"):
        analyze_request(request(big), "local")
    with pytest.raises(InputError, match="20 MiB"):
        analyze_request(AnalysisRequest(image_path=str(path)), "local")


def test_long_base64_is_rejected_before_decoding(monkeypatch):
    """제한보다 긴 base64는 디코딩하지 않는다."""

    def fail(*args, **kwargs):
        """디코딩이 호출되면 테스트를 실패시킨다."""
        raise AssertionError("디코딩하면 안 됩니다.")

    monkeypatch.setattr(loader.base64, "b64decode", fail)
    text = "A" * (loader.MAX_BASE64_LENGTH + 1)

    with pytest.raises(InputError, match="20 MiB"):
        analyze_request(AnalysisRequest(image_base64=text), "local")


def jpeg_of_size(width: int, height: int) -> bytes:
    """작은 JPEG의 헤더(SOF0)에 적힌 크기만 바꾼다. Pillow로 크기를 읽는 경로용이다."""
    data = bytearray(image_bytes("JPEG"))
    # SOF0 구조: 마커(2) + 길이(2) + 정밀도(1) + 높이(2) + 너비(2)
    start = data.index(b"\xff\xc0") + 5
    data[start : start + 4] = height.to_bytes(2, "big") + width.to_bytes(2, "big")
    return bytes(data)


# 5천만 초과, Pillow 경고 구간, Pillow 오류 구간을 모두 확인한다.
# PNG는 헤더를 직접 읽고 JPEG는 Pillow를 거치므로 둘 다 확인한다.
@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
@pytest.mark.parametrize("make", [png_of_size, jpeg_of_size])
@pytest.mark.parametrize("side", [7_100, 10_000, 20_000])
def test_pixel_limit(make, side):
    """픽셀 수가 5천만을 넘으면 InputError다."""
    with pytest.raises(InputError, match="픽셀"):
        analyze_bytes(make(side, side), "local")


@pytest.mark.filterwarnings("error::PIL.Image.DecompressionBombWarning")
def test_pixel_warning_as_error():
    """Pillow 경고가 예외로 설정된 환경에서도 InputError다."""
    with pytest.raises(InputError, match="픽셀"):
        analyze_bytes(jpeg_of_size(10_000, 10_000), "local")


def test_png_with_large_compressed_workflow():
    """압축을 풀면 1 MiB가 넘는 ComfyUI 워크플로가 든 PNG도 거부하지 않고 확정한다."""
    workflow = json.dumps({"nodes": [{"type": "KSampler", "note": "x" * 2_000_000}]})
    info = PngImagePlugin.PngInfo()
    info.add_text("workflow", workflow, zip=True)

    report = analyze_bytes(image_bytes("PNG", pnginfo=info), "local")

    assert report.status == "confirmed"
    assert report.file_info.generation[0].tool == "ComfyUI"


@pytest.mark.parametrize(
    "data",
    [b"", b"plain text", image_bytes("GIF"), image_bytes("BMP")],
    ids=["empty", "text", "gif", "bmp"],
)
def test_unsupported_format(data):
    """지원하지 않는 형식은 거부한다."""
    with pytest.raises(InputError, match="JPEG, PNG, WebP"):
        analyze_bytes(data, "local")


@pytest.mark.parametrize(
    "data",
    [b"\xff\xd8\xff garbage", b"\x89PNG\r\n\x1a\ngarbage", b"RIFF\x00\x00\x00\x00WEBPgarbage"],
    ids=["jpeg", "png", "webp"],
)
def test_broken_image(data):
    """시그니처만 맞고 열리지 않는 파일은 내부 오류 문자열 없이 거부한다."""
    with pytest.raises(InputError) as caught:
        analyze_bytes(data, "local")

    assert str(caught.value) == "이미지 파일을 열 수 없습니다. 손상된 파일인지 확인하세요."


@pytest.mark.parametrize("fmt", ["MPO", "PNG", "WEBP"])
def test_multi_frame_images_are_accepted(fmt):
    """MPO(스마트폰 JPEG), APNG, 애니메이션 WebP는 거부하지 않는다."""
    second = Image.new("RGB", (4, 4), "red")

    data = image_bytes(fmt, save_all=True, append_images=[second])

    assert analyze_bytes(data, "local").status == "needs_judgment"
