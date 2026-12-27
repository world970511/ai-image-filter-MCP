"""이미지 메타데이터에서 AI 생성 기록과 편집 도구를 찾는 1계층 모듈.

원시 값 꺼내기(container), 생성 흔적 판별(generators), 편집 도구 판별(editors)을 묶는다.
"""

from dataclasses import dataclass, field
from typing import Literal

from src.schemas import EditingTool, GenerationInfo

from .container import RawMetadata, read_metadata
from .editors import match_editing_tool
from .generators import (
    decode_user_comment,
    match_ai_tool,
    parse_comfy_exif,
    parse_comfy_prompt,
    parse_comfy_workflow,
    parse_invokeai,
    parse_parameters,
    parse_xmp,
)

__all__ = ["MetadataFindings", "extract_metadata", "match_editing_tool"]


@dataclass
class MetadataFindings:
    """메타데이터 분석 결과."""

    generation: list[GenerationInfo] = field(default_factory=list)  # 확정 근거
    xmp_ai_usage: Literal["generated", "edited"] | None = None  # XMP DigitalSourceType
    editing_tools: list[EditingTool] = field(default_factory=list)  # 확정 근거 아님
    evidence: list[str] = field(default_factory=list)  # 사람이 읽을 한국어 근거
    has_any_metadata: bool = False


def extract_metadata(data: bytes, mime_type: str) -> MetadataFindings:
    """원본 바이트와 MIME을 받아 AI 생성 기록, 편집 도구, 근거를 돌려준다.

    손상된 항목은 건너뛰며 예외를 던지지 않는다.
    """
    # 컨테이너에서 원시 값을 한 번에 꺼낸다.
    raw = read_metadata(data, mime_type)
    findings = MetadataFindings(has_any_metadata=raw.has_any)

    # 프롬프트 기록, XMP, 도구 이름 순으로 판별한다.
    _collect_prompts(raw, findings)
    tool_fields = _collect_xmp(raw, findings)
    _collect_tools(raw, tool_fields, findings)

    # 민감 정보는 값 없이 있다는 사실만 알린다.
    if raw.has_gps:
        findings.evidence.append("EXIF에 GPS 위치 정보가 있습니다(값은 담지 않음).")
    if raw.has_serial:
        findings.evidence.append("EXIF에 기기 일련번호가 있습니다(값은 담지 않음).")
    return findings


def _collect_prompts(raw: RawMetadata, findings: MetadataFindings) -> None:
    """PNG 텍스트와 EXIF에서 로컬 생성 도구의 기록을 찾아 findings에 더한다."""
    # PNG는 키워드마다 해당 도구의 형식 검사기를 적용한다.
    parsers = {
        "parameters": parse_parameters,
        "prompt": parse_comfy_prompt,
        "workflow": parse_comfy_workflow,
        "invokeai_metadata": parse_invokeai,
    }
    found = [
        parsers[key](text, f"png:{key}") for key, text in raw.png_texts if key in parsers
    ]

    # JPEG·WebP의 WebUI·SwarmUI·Fooocus 기록은 EXIF UserComment에 있다.
    if raw.exif_user_comment is not None:
        comment = decode_user_comment(raw.exif_user_comment)
        found.append(parse_parameters(comment, "exif:UserComment"))

    # ComfyUI의 WebP 기록은 카메라 이름 등이 들어가는 EXIF 칸에 있다.
    found += [parse_comfy_exif(text, f"exif:{name}") for name, text in raw.exif_texts]

    # 형식이 맞은 것만 근거로 남긴다. 근거 문장에는 파일의 문자열을 넣지 않는다.
    for info in found:
        if info is not None:
            findings.generation.append(info)
            findings.evidence.append(f"{info.source_field}에 {info.tool} 생성 기록이 있습니다.")


def _collect_xmp(raw: RawMetadata, findings: MetadataFindings) -> list[tuple[str, str]]:
    """XMP의 AI 사용 구분을 findings에 담고, CreatorTool을 (필드, 값) 목록으로 돌려준다."""
    if raw.xmp is None:
        return []
    usage, creator_tools = parse_xmp(raw.xmp)

    if usage is not None:
        findings.xmp_ai_usage = usage
        label = "AI 생성" if usage == "generated" else "AI 편집(합성)"
        findings.evidence.append(f"XMP DigitalSourceType에 {label}으로 표시되어 있습니다.")
    return [("xmp:CreatorTool", value) for value in creator_tools]


def _collect_tools(
    raw: RawMetadata, tool_fields: list[tuple[str, str]], findings: MetadataFindings
) -> None:
    """도구를 적는 필드에서만 AI 생성 도구와 편집 도구를 찾아 findings에 더한다."""
    # 설명·댓글·작성자 필드는 일반 단어로 오인할 수 있어 보지 않는다.
    fields = list(tool_fields)
    if raw.exif_software:
        fields.append(("exif:Software", raw.exif_software))
    fields += [
        (f"png:{key}", text) for key, text in raw.png_texts if key in ("Software", "Creator")
    ]

    seen: set[tuple[str, str]] = set()
    for source, value in fields:
        generator = match_ai_tool(value, source)
        editor = match_editing_tool(value, source)

        # 같은 필드의 같은 도구는 한 번만 담는다.
        if generator and (generator.tool, source) not in seen:
            seen.add((generator.tool, source))
            findings.generation.append(generator)
            findings.evidence.append(f"{source}에 AI 생성 도구 {generator.tool} 이름이 있습니다.")
        # 생성 도구로 이미 잡은 이름은 편집 도구에 중복해서 담지 않는다.
        if editor and (editor.name, source) not in seen:
            seen.add((editor.name, source))
            findings.editing_tools.append(editor)
            findings.evidence.append(f"{source}에 편집 도구 {editor.name} 이름이 있습니다.")
