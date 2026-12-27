"""메타데이터 값에서 AI 생성 흔적(로컬 생성 도구의 기록, 도구 이름, XMP)을 판별한다.

여기서 인정한 결과는 확정으로 이어지므로, 필드 이름이 아니라 내용의 형식을 확인한다.
"""

import json
import re
from itertools import islice
from typing import Literal
from xml.etree.ElementTree import Element

from defusedxml import ElementTree

from src.schemas import GenerationInfo
from src.textutil import PROMPT_LIMIT, clean_text

from .editors import word_pattern

# IPTC DigitalSourceType과 XMP 기본 속성의 네임스페이스
_IPTC_NS = "http://iptc.org/std/Iptc4xmpExt/2008-02-29/"
_XMP_NS = "http://ns.adobe.com/xap/1.0/"
_RDF_RESOURCE = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}resource"
# XMP 항목 하나의 안쪽에서 살펴볼 요소 수. 정상 파일은 Bag/Seq와 li 몇 개뿐이다.
_MAX_NESTED_VALUES = 20

# 생성 도구의 (표준 이름, 정규식). 사람 이름이나 일반 단어가 되는 말은 단독으로 넣지 않는다.
_AI_TOOLS = tuple(
    (name, word_pattern(pattern))
    for name, pattern in (
        ("Midjourney", r"midjourney"),
        ("DALL-E", r"dall[-·• ]?e"),
        ("ChatGPT", r"chatgpt"),
        ("GPT Image", r"gpt-image"),
        ("Stable Diffusion", r"stable[ -]?diffusion"),
        ("ComfyUI", r"comfyui"),
        ("AUTOMATIC1111", r"automatic1111"),
        ("InvokeAI", r"invokeai"),
        ("Fooocus", r"fooocus"),
        ("NovelAI", r"novelai"),
        ("Adobe Firefly", r"adobe firefly"),
        ("Google Imagen", r"google imagen"),
        ("Google Gemini", r"google gemini"),
        ("Bing Image Creator", r"bing image creator"),
        ("Leonardo.Ai", r"leonardo\.ai"),
        ("Ideogram", r"ideogram\.ai"),
        ("Draw Things", r"draw things(?= |$)"),
    )
)

# WebUI 설정 줄의 시작과, 함께 있어야 하는 설정 항목
_STEPS = re.compile(r"Steps:\s*\d+")
_WEBUI_KEYS = re.compile(r"(?:Sampler|CFG scale|Seed):")
_NEGATIVE = re.compile(r"(?:^|\n)Negative prompt:")
_MODEL = re.compile(r"(?:^|,)\s*Model:\s*([^,\n]+)")


def _prompt_info(
    tool: str,
    source_field: str,
    prompt: str,
    negative: str = "",
    model: str = "",
) -> GenerationInfo:
    """꺼낸 프롬프트와 모델 이름을 정리해 GenerationInfo를 만든다."""
    # 이미지에서 나온 문자열은 모두 정리하고, 잘렸는지를 함께 알린다.
    text, cut = clean_text(prompt, PROMPT_LIMIT)
    neg, neg_cut = clean_text(negative, PROMPT_LIMIT)
    model_name, _ = clean_text(model)
    return GenerationInfo(
        tool=tool,
        model=model_name or None,
        prompt=text or None,
        negative_prompt=neg or None,
        prompt_truncated=cut or neg_cut,
        source_field=source_field,
    )


def parse_webui(text: str, source_field: str) -> GenerationInfo | None:
    """WebUI 생성 설정 형식의 문자열이면 GenerationInfo, 아니면 None을 돌려준다."""
    # 설정 줄은 맨 뒤에 있으므로 마지막 'Steps: 숫자'를 기준으로 나눈다.
    matches = list(_STEPS.finditer(text))
    if not matches:
        return None
    start = matches[-1].start()
    head, settings = text[:start], text[start:]

    # 'Steps'만으로는 일반 문장일 수 있어 다른 설정 항목을 하나 이상 요구한다.
    if not _WEBUI_KEYS.search(settings):
        return None

    # 설정 앞부분은 '프롬프트 + (선택) Negative prompt:' 구조다.
    parts = _NEGATIVE.split(head, maxsplit=1)
    model = _MODEL.search(settings)
    return _prompt_info(
        "Stable Diffusion WebUI",
        source_field,
        parts[0],
        parts[1] if len(parts) > 1 else "",
        model.group(1) if model else "",
    )


def decode_user_comment(value: bytes | str) -> str:
    """EXIF UserComment(앞 8바이트가 문자 코드)를 문자열로 바꾼다."""
    # Pillow가 이미 문자열로 준 경우는 그대로 쓴다.
    if isinstance(value, str):
        return value.rstrip("\x00")
    code, body = value[:8], value[8:]

    if code == b"UNICODE\x00":
        # BOM이 있으면 그것을 따른다.
        if body[:2] in (b"\xfe\xff", b"\xff\xfe"):
            return body.decode("utf-16", errors="replace").rstrip("\x00")
        # BOM이 없으면 영문 글자의 0 바이트가 앞(BE)인지 뒤(LE)인지 세어 판단한다.
        encoding = "utf-16-be" if body[0::2].count(0) >= body[1::2].count(0) else "utf-16-le"
        return body.decode(encoding, errors="replace").rstrip("\x00")

    # ASCII와 미지정 코드는 UTF-8로 읽고, 코드가 없는 비표준 값은 통째로 읽는다.
    if code not in (b"ASCII\x00\x00\x00", b"\x00" * 8):
        body = value
    return body.decode("utf-8", errors="replace").rstrip("\x00")


def _load_object(text: str) -> dict | None:
    """문자열이 JSON 객체면 dict, 깨졌거나 다른 형식이면 None을 돌려준다."""
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):  # 지나치게 깊은 중첩도 손상으로 본다.
        return None
    return value if isinstance(value, dict) else None


def parse_comfy_prompt(text: str, source_field: str) -> GenerationInfo | None:
    """ComfyUI 'prompt' JSON(실행 그래프)이면 GenerationInfo, 아니면 None을 돌려준다."""
    graph = _load_object(text)
    if graph is None:
        return None

    # 노드는 class_type과 inputs를 함께 가진 객체다.
    nodes = [
        node
        for node in graph.values()
        if isinstance(node, dict) and "class_type" in node and "inputs" in node
    ]
    if not nodes:
        return None

    # 텍스트 인코더 노드에 직접 적힌 문장만 모은다(다른 노드를 가리키는 연결은 제외).
    prompts = [
        node["inputs"]["text"]
        for node in nodes
        if str(node["class_type"]).startswith("CLIPTextEncode")
        and isinstance(node["inputs"], dict)
        and isinstance(node["inputs"].get("text"), str)
    ]
    return _prompt_info("ComfyUI", source_field, "\n".join(prompts))


def parse_comfy_workflow(text: str, source_field: str) -> GenerationInfo | None:
    """ComfyUI 'workflow' JSON(편집 화면 구성)이면 GenerationInfo, 아니면 None을 돌려준다."""
    workflow = _load_object(text)
    nodes = workflow.get("nodes") if workflow else None

    # nodes가 비어 있지 않고 type을 가진 항목이 있어야 ComfyUI 형식으로 인정한다.
    if not isinstance(nodes, list) or not any(isinstance(n, dict) and "type" in n for n in nodes):
        return None
    return GenerationInfo(tool="ComfyUI", source_field=source_field)


def parse_comfy_exif(text: str, source_field: str) -> GenerationInfo | None:
    """ComfyUI가 WebP의 EXIF에 넣는 'prompt:{...}', 'workflow:{...}'이면 GenerationInfo다."""
    # 보통 카메라 이름이 들어가는 칸이므로 머리말과 JSON 형식을 모두 확인한다.
    key, _, body = text.partition(":")
    if key == "prompt":
        return parse_comfy_prompt(body, source_field)
    if key == "workflow":
        return parse_comfy_workflow(body, source_field)
    return None


def _text(values: dict, key: str) -> str:
    """JSON 객체에서 문자열 값만 꺼낸다. 없거나 다른 자료형이면 빈 문자열이다."""
    value = values.get(key)
    return value if isinstance(value, str) else ""


def parse_invokeai(text: str, source_field: str) -> GenerationInfo | None:
    """InvokeAI 'invokeai_metadata' JSON이면 GenerationInfo, 아니면 None을 돌려준다."""
    meta = _load_object(text)
    if meta is None:
        return None

    # InvokeAI가 붙이는 항목과 생성 설정이 함께 있어야 인정한다.
    if not ("app_version" in meta or "generation_mode" in meta):
        return None
    if not ("positive_prompt" in meta or "seed" in meta):
        return None

    # 모델은 객체로 저장되며, 이름 항목은 버전에 따라 다르다.
    model = meta.get("model")
    name = (_text(model, "name") or _text(model, "model_name")) if isinstance(model, dict) else ""
    return _prompt_info(
        "InvokeAI",
        source_field,
        _text(meta, "positive_prompt"),
        _text(meta, "negative_prompt"),
        name,
    )


def _parse_swarm(values: dict, source_field: str) -> GenerationInfo | None:
    """SwarmUI의 JSON 객체면 GenerationInfo, 아니면 None을 돌려준다."""
    params = values.get("sui_image_params")
    if not isinstance(params, dict) or not ("prompt" in params or "model" in params):
        return None
    return _prompt_info(
        "SwarmUI",
        source_field,
        _text(params, "prompt"),
        _text(params, "negativeprompt"),
        _text(params, "model"),
    )


def _parse_fooocus(values: dict, source_field: str) -> GenerationInfo | None:
    """Fooocus의 JSON 객체면 GenerationInfo, 아니면 None을 돌려준다."""
    # full_prompt는 Fooocus가 확장한 프롬프트 목록으로, 다른 도구의 기록과 구별된다.
    if not (isinstance(values.get("full_prompt"), list) and _text(values, "base_model")):
        return None
    return _prompt_info(
        "Fooocus",
        source_field,
        _text(values, "prompt"),
        _text(values, "negative_prompt"),
        _text(values, "base_model"),
    )


def parse_parameters(text: str, source_field: str) -> GenerationInfo | None:
    """여러 도구가 함께 쓰는 칸(PNG parameters, EXIF UserComment)의 생성 기록을 판별한다."""
    # JSON을 먼저 본다. 프롬프트 안의 문장을 WebUI 설정으로 잘못 읽지 않기 위해서다.
    values = _load_object(text)
    if values is not None:
        info = _parse_swarm(values, source_field) or _parse_fooocus(values, source_field)
        if info is not None:
            return info
    return parse_webui(text, source_field)


def match_ai_tool(value: str, source_field: str) -> GenerationInfo | None:
    """도구 이름 필드의 값이 알려진 AI 생성 도구면 GenerationInfo, 아니면 None을 돌려준다."""
    value = value.strip()[:1000]

    # FLUX 공식 코드는 'AI generated;txt2img;flux' 형식으로 남긴다.
    lowered = value.lower()
    if lowered.startswith("ai generated;") and "flux" in lowered:
        return GenerationInfo(tool="FLUX", source_field=source_field)

    # 그 밖에는 목록의 이름을 단어 단위로 찾는다.
    for name, pattern in _AI_TOOLS:
        if pattern.search(value):
            return GenerationInfo(tool=name, source_field=source_field)
    return None


def _property_values(root: Element, namespace: str, name: str) -> list[str]:
    """XMP 트리에서 속성 표기와 요소 표기를 모두 뒤져 해당 항목의 값들을 돌려준다."""
    tag = f"{{{namespace}}}{name}"
    values: list[str] = []
    for element in root.iter():
        # 속성 표기: <rdf:Description ns:name="값">
        if tag in element.attrib:
            values.append(element.attrib[tag])
        # 요소 표기: 본문, rdf:resource, 또는 안쪽에 감싼 값
        if element.tag == tag:
            # 같은 태그를 깊게 중첩하면 처리 시간이 제곱으로 늘어나므로 안쪽은 일부만 본다.
            for child in islice(element.iter(), _MAX_NESTED_VALUES):
                if child.text and child.text.strip():
                    values.append(child.text)
                if _RDF_RESOURCE in child.attrib:
                    values.append(child.attrib[_RDF_RESOURCE])
    return [value.strip() for value in values]


def parse_xmp(xmp: bytes) -> tuple[Literal["generated", "edited"] | None, list[str]]:
    """XMP 바이트에서 (AI 사용 구분, CreatorTool 값 목록)을 꺼낸다. 깨졌으면 (None, [])."""
    # 외부 개체 공격을 막기 위해 defusedxml로만 읽는다. 끝의 NUL 채움은 먼저 없앤다.
    try:
        root = ElementTree.fromstring(xmp.strip(b"\x00 \t\r\n"))
    except Exception:  # 문법 오류, 금지된 개체, 알 수 없는 인코딩 모두 건너뛴다.
        return None, []

    # 값은 URI이므로 마지막 경로 조각으로 비교한다.
    kinds = {
        value.rstrip("/").rsplit("/", 1)[-1]
        for value in _property_values(root, _IPTC_NS, "DigitalSourceType")
    }
    usage: Literal["generated", "edited"] | None = None
    # 둘 다 있으면 편집으로 본다.
    if "compositeWithTrainedAlgorithmicMedia" in kinds:
        usage = "edited"
    elif "trainedAlgorithmicMedia" in kinds:
        usage = "generated"

    return usage, _property_values(root, _XMP_NS, "CreatorTool")
