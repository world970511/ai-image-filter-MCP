"""메타데이터 추출과 판별 규칙을 코드로 만든 이미지로 검증한다."""

import io
import json
import time
import zlib

import pytest
from PIL import Image, PngImagePlugin

from src.metadata import extract_metadata, match_editing_tool
from src.metadata import container

# 테스트에서 쓰는 MIME과 Pillow 저장 형식
FORMATS = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
# WebUI가 남기는 형식의 예
WEBUI = (
    "a red fox\nin snow\nNegative prompt: blurry\n"
    "Steps: 20, Sampler: Euler a, CFG scale: 7, Seed: 1, Model: sdxl_base"
)
SOURCE_URI = "http://cv.iptc.org/newscodes/digitalsourcetype/"


def make(mime: str, **options) -> bytes:
    """MIME과 저장 옵션을 받아 작은 이미지의 바이트를 만든다."""
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, format=FORMATS[mime], **options)
    return buffer.getvalue()


def chunk(kind: bytes, body: bytes) -> bytes:
    """PNG 청크 하나(길이, 종류, 본문, CRC)를 만든다."""
    crc = zlib.crc32(kind + body).to_bytes(4, "big")
    return len(body).to_bytes(4, "big") + kind + body + crc


def png_with(*chunks: bytes) -> bytes:
    """기본 PNG의 IDAT 뒤(IEND 앞)에 청크들을 끼워 넣는다."""
    base = make("image/png")
    # IEND 청크는 항상 마지막 12바이트다.
    return base[:-12] + b"".join(chunks) + base[-12:]


def text_png(**texts: str) -> bytes:
    """키워드별 텍스트를 가진 PNG를 만든다."""
    info = PngImagePlugin.PngInfo()
    for key, value in texts.items():
        info.add_text(key, value)
    return make("image/png", pnginfo=info)


def exif_bytes(software: str | None = None, comment: bytes | None = None, extra=None) -> bytes:
    """Software, UserComment, 추가 ExifIFD 태그를 담은 EXIF 블록을 만든다."""
    exif = Image.Exif()
    if software:
        exif[0x0131] = software
    sub = dict(extra or {})
    if comment is not None:
        sub[0x9286] = comment
    if sub:
        exif[0x8769] = sub
    return exif.tobytes()


def xmp(body: str) -> bytes:
    """rdf:Description 안쪽 표기(속성 또는 요소)를 받아 XMP 패킷을 만든다."""
    return (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        'xmlns:ext="http://iptc.org/std/Iptc4xmpExt/2008-02-29/" '
        'xmlns:xmp="http://ns.adobe.com/xap/1.0/">'
        f"{body}</rdf:RDF></x:xmpmeta>"
    ).encode()


def with_xmp(mime: str, packet: bytes) -> bytes:
    """형식에 맞는 방법으로 XMP를 담은 이미지를 만든다."""
    if mime == "image/png":
        info = PngImagePlugin.PngInfo()
        info.add_itxt("XML:com.adobe.xmp", packet.decode())
        return make(mime, pnginfo=info)
    return make(mime, xmp=packet)


@pytest.mark.parametrize("mime", FORMATS)
def test_exif_software_in_every_format(mime):
    """세 형식 모두 EXIF Software에서 AI 도구 이름을 찾는다."""
    result = extract_metadata(make(mime, exif=exif_bytes("Midjourney v6")), mime)

    assert [(g.tool, g.source_field) for g in result.generation] == [
        ("Midjourney", "exif:Software")
    ]
    assert result.has_any_metadata


@pytest.mark.parametrize("mime", FORMATS)
def test_xmp_in_every_format(mime):
    """세 형식 모두 XMP의 DigitalSourceType과 CreatorTool을 읽는다."""
    packet = xmp(
        f'<rdf:Description ext:DigitalSourceType="{SOURCE_URI}trainedAlgorithmicMedia" '
        'xmp:CreatorTool="Adobe Photoshop 26.0"/>'
    )
    result = extract_metadata(with_xmp(mime, packet), mime)

    assert result.xmp_ai_usage == "generated"
    assert [t.name for t in result.editing_tools] == ["Adobe Photoshop"]
    assert result.generation == []


def test_xmp_element_form_and_edited_wins():
    """요소 표기도 읽으며, 생성과 합성 표시가 함께 있으면 edited다."""
    packet = xmp(
        "<rdf:Description>"
        f"<ext:DigitalSourceType>{SOURCE_URI}trainedAlgorithmicMedia</ext:DigitalSourceType>"
        "<ext:DigitalSourceType "
        f'rdf:resource="{SOURCE_URI}compositeWithTrainedAlgorithmicMedia"/>'
        "<xmp:CreatorTool>ComfyUI</xmp:CreatorTool></rdf:Description>"
    )
    result = extract_metadata(with_xmp("image/jpeg", packet), "image/jpeg")

    assert result.xmp_ai_usage == "edited"
    assert [g.source_field for g in result.generation] == ["xmp:CreatorTool"]


def test_camera_source_type_is_not_ai():
    """AI가 아닌 DigitalSourceType은 무시한다."""
    packet = xmp(f'<rdf:Description ext:DigitalSourceType="{SOURCE_URI}digitalCapture"/>')

    result = extract_metadata(with_xmp("image/webp", packet), "image/webp")

    assert result.xmp_ai_usage is None


@pytest.mark.parametrize(
    "packet",
    [
        b"<x:xmpmeta",
        # 내부 개체 선언은 defusedxml이 거부해야 한다.
        b'<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>',
    ],
)
def test_broken_or_unsafe_xmp_is_skipped(packet):
    """깨지거나 위험한 XMP는 예외 없이 건너뛴다."""
    result = extract_metadata(make("image/jpeg", xmp=packet), "image/jpeg")

    assert result.xmp_ai_usage is None
    assert result.generation == []
    assert result.has_any_metadata


def test_deeply_nested_xmp_is_fast():
    """같은 태그를 깊게 중첩한 XMP로 서버를 오래 붙잡을 수 없어야 한다."""
    # 안쪽을 끝까지 보던 구현에서는 이 크기에서 10초 넘게 걸렸다.
    depth = 30_000
    packet = xmp("<ext:DigitalSourceType>" * depth + "</ext:DigitalSourceType>" * depth)

    started = time.perf_counter()
    extract_metadata(with_xmp("image/png", packet), "image/png")

    assert time.perf_counter() - started < 3


def test_webui_png_parameters():
    """WebUI 기록을 프롬프트, 부정 프롬프트, 모델로 나눈다."""
    info = extract_metadata(text_png(parameters=WEBUI), "image/png").generation[0]

    assert info.tool == "Stable Diffusion WebUI"
    assert info.prompt == "a red fox\nin snow"
    assert info.negative_prompt == "blurry"
    assert info.model == "sdxl_base"
    assert info.source_field == "png:parameters"
    assert not info.prompt_truncated


@pytest.mark.parametrize(
    "text",
    ["just some settings", "Steps: 3 to make bread", "Sampler: x, Seed: 1", "Steps: many, Seed: 1"],
)
def test_non_webui_parameters_rejected(text):
    """WebUI 형식이 아닌 parameters는 근거가 아니다."""
    result = extract_metadata(text_png(parameters=text), "image/png")

    assert result.generation == []
    assert result.has_any_metadata


@pytest.mark.parametrize(
    "comment",
    [
        b"UNICODE\x00" + WEBUI.encode("utf-16-be"),
        b"UNICODE\x00" + WEBUI.encode("utf-16-le"),
        b"UNICODE\x00" + WEBUI.encode("utf-16"),
        b"ASCII\x00\x00\x00" + WEBUI.encode(),
    ],
    ids=["be", "le", "bom", "ascii"],
)
@pytest.mark.parametrize("mime", ["image/jpeg", "image/webp"])
def test_webui_user_comment_encodings(mime, comment):
    """EXIF UserComment의 UTF-16 BE·LE·BOM과 ASCII를 모두 읽는다."""
    result = extract_metadata(make(mime, exif=exif_bytes(comment=comment)), mime)

    assert [g.source_field for g in result.generation] == ["exif:UserComment"]
    assert result.generation[0].prompt == "a red fox\nin snow"


def test_long_prompt_is_cleaned_and_truncated():
    """긴 프롬프트는 자르고 표시하며 제어 문자를 지운다."""
    text = "a\x07" + "b" * 5000 + "\nSteps: 1, Seed: 2"

    info = extract_metadata(text_png(parameters=text), "image/png").generation[0]

    assert info.prompt_truncated
    assert len(info.prompt) == 2000
    assert "\x07" not in info.prompt


def test_comfy_prompt_and_workflow():
    """ComfyUI의 prompt와 workflow를 인정하고 인코더 노드의 문장을 꺼낸다."""
    graph = {
        "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "a castle"}},
        "2": {"class_type": "CLIPTextEncodeSDXL", "inputs": {"text": ["1", 0]}},
        "3": {"class_type": "SaveImage", "inputs": {"text": "ignored"}},
    }
    data = text_png(prompt=json.dumps(graph), workflow=json.dumps({"nodes": [{"type": "KSampler"}]}))

    result = extract_metadata(data, "image/png")

    assert [(g.tool, g.source_field) for g in result.generation] == [
        ("ComfyUI", "png:prompt"),
        ("ComfyUI", "png:workflow"),
    ]
    assert result.generation[0].prompt == "a castle"


@pytest.mark.parametrize(
    "key, value",
    [
        ("prompt", "{broken"),
        ("prompt", "a cat on a sofa"),
        ("prompt", "[1, 2]"),
        ("prompt", '{"1": {"class_type": "X"}}'),
        ("prompt", "[" * 100_000),
        ("workflow", "{broken"),
        ("workflow", '{"nodes": []}'),
        ("workflow", '{"nodes": [{"id": 1}]}'),
        ("workflow", '{"nodes": "type"}'),
    ],
)
def test_invalid_comfy_json_rejected(key, value):
    """깨졌거나 ComfyUI 구조가 아닌 JSON은 근거가 아니다."""
    assert extract_metadata(text_png(**{key: value}), "image/png").generation == []


def test_png_software_creator_and_flux():
    """PNG Software·Creator와 FLUX 형식을 찾는다."""
    data = text_png(Software="NovelAI", Creator="AI generated;txt2img;flux")

    result = extract_metadata(data, "image/png")

    assert [(g.tool, g.source_field) for g in result.generation] == [
        ("NovelAI", "png:Software"),
        ("FLUX", "png:Creator"),
    ]


@pytest.mark.parametrize("value", ["Claude", "Gemini", "GPT", "Flux", "Claude Monet"])
def test_ambiguous_words_alone_are_not_tools(value):
    """사람 이름이나 일반 단어가 될 수 있는 말만으로는 확정하지 않는다."""
    assert extract_metadata(text_png(Software=value), "image/png").generation == []


def test_description_fields_are_ignored():
    """설명·댓글·작성자 필드는 도구 이름을 찾지 않는다."""
    data = text_png(
        Description="Claude Monet", Comment="made with Midjourney", Author="ComfyUI"
    )

    result = extract_metadata(data, "image/png")

    assert result.generation == []
    assert result.editing_tools == []


def test_editing_tools():
    """편집 도구는 generation이 아닌 editing_tools에 담고 AI 기능 유무를 표시한다."""
    photoshop = match_editing_tool("Adobe Photoshop 2025", "exif:Software")
    gimp = match_editing_tool("GIMP 2.10", "png:Software")

    assert (photoshop.name, photoshop.has_ai_features) == ("Adobe Photoshop", True)
    assert (gimp.name, gimp.has_ai_features) == ("GIMP", False)
    assert match_editing_tool("Canvas Draw", "x") is None
    assert match_editing_tool("Adobe Firefly", "x") is None

    result = extract_metadata(make("image/jpeg", exif=exif_bytes("GIMP 2.10")), "image/jpeg")
    assert result.generation == []
    assert [t.name for t in result.editing_tools] == ["GIMP"]


def test_gps_and_serial_report_presence_only():
    """GPS와 일련번호는 값 없이 존재만 알린다."""
    exif = Image.Exif()
    exif[0x8769] = {0xA431: "SERIAL-12345"}
    exif[0x8825] = {1: "N", 2: (37.0, 33.0, 0.0)}

    result = extract_metadata(make("image/jpeg", exif=exif.tobytes()), "image/jpeg")

    joined = " ".join(result.evidence)
    assert "GPS" in joined and "일련번호" in joined
    assert "SERIAL-12345" not in joined and "37" not in joined


def test_png_exif_chunk():
    """PNG의 eXIf 청크에서도 EXIF를 읽는다."""
    result = extract_metadata(make("image/png", exif=exif_bytes("ComfyUI")), "image/png")

    assert [g.source_field for g in result.generation] == ["exif:Software"]


@pytest.mark.parametrize("mime", FORMATS)
def test_no_metadata(mime):
    """메타데이터가 없으면 모두 비어 있다."""
    result = extract_metadata(make(mime), mime)

    assert not result.has_any_metadata
    assert result.generation == [] and result.editing_tools == [] and result.evidence == []


@pytest.mark.parametrize("mime", FORMATS)
@pytest.mark.parametrize("data", [b"", b"not an image", b"\x89PNG\r\n\x1a\n\xff\xff\xff\xfftEXt"])
def test_broken_file_does_not_raise(mime, data):
    """깨진 파일은 예외 없이 빈 결과를 돌려준다."""
    assert extract_metadata(data, mime).generation == []


@pytest.mark.parametrize("mime", ["image/jpeg", "image/webp"])
def test_broken_exif_does_not_raise(mime):
    """깨진 EXIF는 건너뛴다."""
    data = make(mime, exif=b"Exif\x00\x00II*\x00\xff\xff\xff\x7fgarbage")

    assert extract_metadata(data, mime).generation == []


def test_broken_png_exif_keeps_other_chunks():
    """eXIf가 깨져도 다른 텍스트는 읽는다."""
    data = png_with(chunk(b"eXIf", b"garbage"), chunk(b"tEXt", b"parameters\x00" + WEBUI.encode()))

    assert len(extract_metadata(data, "image/png").generation) == 1


@pytest.mark.parametrize(
    "text_chunk",
    [
        chunk(b"tEXt", b"parameters\x00" + WEBUI.encode()),
        chunk(b"zTXt", b"parameters\x00\x00" + zlib.compress(WEBUI.encode())),
        chunk(b"iTXt", b"parameters\x00\x00\x00\x00\x00" + WEBUI.encode()),
        chunk(b"iTXt", b"parameters\x00\x01\x00\x00\x00" + zlib.compress(WEBUI.encode())),
    ],
    ids=["tEXt", "zTXt", "iTXt", "iTXt-compressed"],
)
def test_text_after_idat(text_chunk):
    """IDAT 뒤의 모든 텍스트 청크 종류를 읽는다."""
    result = extract_metadata(png_with(text_chunk), "image/png")

    assert result.generation[0].model == "sdxl_base"


def bomb(size: int) -> bytes:
    """풀면 size 바이트를 넘는 WebUI 형식의 zTXt 청크를 만든다."""
    payload = b"a" * size + b"\nSteps: 1, Seed: 1"
    return chunk(b"zTXt", b"parameters\x00\x00" + zlib.compress(payload))


def test_decompression_bomb_is_skipped():
    """청크 상한을 넘는 압축 텍스트는 버리고 뒤의 청크는 읽는다."""
    good = chunk(b"tEXt", b"Software\x00Midjourney")

    result = extract_metadata(png_with(bomb(container.CHUNK_TEXT_LIMIT), good), "image/png")

    assert [g.tool for g in result.generation] == ["Midjourney"]
    assert result.has_any_metadata


def test_total_text_limit():
    """버린 폭탄까지 합계 상한에 넣어 그 뒤의 텍스트는 풀지 않는다."""
    bombs = [bomb(container.CHUNK_TEXT_LIMIT)] * 2

    raw = container.read_metadata(
        png_with(*bombs, chunk(b"tEXt", b"Software\x00Midjourney")), "image/png"
    )

    assert raw.png_texts == []
    assert raw.has_any


def test_truncated_compressed_stream_is_skipped():
    """끊긴 압축 스트림은 쓰지 않는다."""
    data = png_with(chunk(b"zTXt", b"parameters\x00\x00" + zlib.compress(WEBUI.encode())[:-6]))

    assert extract_metadata(data, "image/png").generation == []


def test_png_pixels_are_not_decoded():
    """픽셀 데이터가 깨져 있어도 메타데이터는 읽는다."""
    header = make("image/png")[:33]  # 시그니처와 IHDR
    data = (
        header
        + chunk(b"IDAT", b"not zlib")
        + chunk(b"tEXt", b"parameters\x00" + WEBUI.encode())
        + chunk(b"IEND", b"")
    )

    assert len(extract_metadata(data, "image/png").generation) == 1


# --- 로컬 생성 도구의 기록 (형식은 각 도구의 공식 소스에서 확인) ---

SWARM = json.dumps(
    {
        "sui_image_params": {
            # 프롬프트에 WebUI 설정처럼 보이는 문장이 있어도 SwarmUI로 판별해야 한다.
            "prompt": "a fox, Steps: 20, Seed: 1",
            "negativeprompt": "blurry",
            "model": "my_lora_mix",
            "swarm_version": "0.9.7",
        }
    }
)
FOOOCUS = json.dumps(
    {
        "prompt": "a fox",
        "negative_prompt": "blurry",
        "full_prompt": ["a fox", "cinematic"],
        "full_negative_prompt": ["blurry"],
        "base_model": "juggernautXL",
        "steps": 30,
    }
)
COMFY_GRAPH = {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "a fox"}}}


def summary(info) -> tuple:
    """비교하기 쉽게 도구, 프롬프트, 부정 프롬프트, 모델만 꺼낸다."""
    return info.tool, info.prompt, info.negative_prompt, info.model


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (SWARM, ("SwarmUI", "a fox, Steps: 20, Seed: 1", "blurry", "my_lora_mix")),
        (FOOOCUS, ("Fooocus", "a fox", "blurry", "juggernautXL")),
    ],
    ids=["swarm", "fooocus"],
)
@pytest.mark.parametrize("mime", FORMATS)
def test_json_parameters(mime, text, expected):
    """SwarmUI·Fooocus의 JSON을 PNG parameters와 JPEG·WebP UserComment에서 읽는다."""
    if mime == "image/png":
        data = text_png(parameters=text)
    else:
        data = make(mime, exif=exif_bytes(comment=b"UNICODE\x00" + text.encode("utf-16-le")))

    result = extract_metadata(data, mime)

    assert [summary(g) for g in result.generation] == [expected]


@pytest.mark.parametrize("mime", ["image/jpeg", "image/webp"])
def test_fooocus_exif_as_saved_by_tool(mime):
    """Fooocus처럼 문자 코드 없이 기본 IFD에 넣은 UserComment도 읽는다."""
    exif = Image.Exif()
    exif[0x9286] = FOOOCUS
    exif[0x0131] = "Fooocus v2.5.5"
    exif[0x927C] = "fooocus"

    result = extract_metadata(make(mime, exif=exif), mime)

    assert [(g.tool, g.source_field) for g in result.generation] == [
        ("Fooocus", "exif:UserComment"),
        ("Fooocus", "exif:Software"),
    ]


@pytest.mark.parametrize("model", [{"name": "my-model"}, {"model_name": "my-model"}])
def test_invokeai_metadata(model):
    """InvokeAI 기록에서 프롬프트와 모델 이름을 꺼낸다."""
    meta = {
        "app_version": "6.0.0",
        "generation_mode": "sdxl_txt2img",
        "positive_prompt": "a fox",
        "negative_prompt": "blurry",
        "model": model,
    }
    result = extract_metadata(text_png(invokeai_metadata=json.dumps(meta)), "image/png")

    assert [summary(g) for g in result.generation] == [("InvokeAI", "a fox", "blurry", "my-model")]


def test_comfy_webp_exif():
    """ComfyUI가 WebP의 Model·Make 칸에 넣은 작업 그래프를 읽는다."""
    exif = Image.Exif()
    exif[0x0110] = "prompt:" + json.dumps(COMFY_GRAPH)
    exif[0x010F] = "workflow:" + json.dumps({"nodes": [{"type": "KSampler"}]})

    result = extract_metadata(make("image/webp", exif=exif), "image/webp")

    assert [(g.tool, g.prompt, g.source_field) for g in result.generation] == [
        ("ComfyUI", "a fox", "exif:Model"),
        ("ComfyUI", None, "exif:Make"),
    ]


@pytest.mark.parametrize(
    ("key", "text"),
    [
        ("parameters", "{}"),
        ("parameters", '{"prompt": "x", "model": "y"}'),
        ("parameters", '{"sui_image_params": "x"}'),
        ("parameters", '{"sui_image_params": {}}'),
        ("parameters", '{"full_prompt": "x", "base_model": "y"}'),
        ("invokeai_metadata", "[]"),
        ("invokeai_metadata", '{"app_version": "6.0.0"}'),
        ("invokeai_metadata", '{"positive_prompt": "x"}'),
        ("invokeai_metadata", "{broken"),
    ],
)
def test_unknown_json_is_not_evidence(key, text):
    """필드 이름이나 일부 항목만 비슷한 JSON은 근거가 아니다."""
    assert extract_metadata(text_png(**{key: text}), "image/png").generation == []


def test_wrong_value_types_do_not_raise():
    """값의 자료형이 예상과 달라도 예외 없이 확인된 항목만 담는다."""
    meta = {"app_version": 1, "seed": 1, "positive_prompt": ["x"], "model": "y"}

    result = extract_metadata(text_png(invokeai_metadata=json.dumps(meta)), "image/png")

    assert [summary(g) for g in result.generation] == [("InvokeAI", None, None, None)]


@pytest.mark.parametrize("value", ["Canon EOS R5", "prompt: portrait", "workflow:{}", "prompt:{}"])
def test_camera_fields_are_not_evidence(value):
    """카메라 이름이나 형식이 다른 글은 ComfyUI 기록으로 보지 않는다."""
    exif = Image.Exif()
    exif[0x0110] = value
    exif[0x010F] = "Canon"

    assert extract_metadata(make("image/jpeg", exif=exif), "image/jpeg").generation == []
