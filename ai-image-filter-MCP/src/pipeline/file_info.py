"""1계층: 메타데이터와 C2PA를 확인해 파일 정보를 모으고 확정 여부를 정한다(DESIGN 4.1)."""

from src.metadata import MetadataFindings, extract_metadata, match_editing_tool
from src.provenance import C2paFindings, load_official_anchors, verify_c2pa
from src.schemas import Confirmation, EditingTool, FileInfo

# 메타데이터가 전혀 없을 때의 근거 문장. C2PA 유무는 C2PA 확인 결과가 따로 알린다.
NO_METADATA_EVIDENCE = "EXIF, XMP, 생성 프롬프트가 없습니다."


def inspect_file_info(
    data: bytes, mime_type: str, trust_anchors_pem: str | None = None
) -> tuple[FileInfo, Confirmation | None]:
    """검사를 마친 원본 바이트를 받아 (파일 정보, 확정 결과 또는 None)을 돌려준다.

    trust_anchors_pem을 주지 않으면 저장소에 포함된 C2PA 공식 신뢰 목록을 쓴다.
    """
    if trust_anchors_pem is None:
        trust_anchors_pem = load_official_anchors()

    # 두 확인은 서로 독립적이므로 모두 실행해 근거를 빠짐없이 모은다.
    c2pa = verify_c2pa(data, mime_type, trust_anchors_pem)
    metadata = extract_metadata(data, mime_type)

    # 찾지 못한 것도 근거로 남겨, 확인을 했다는 사실을 알린다.
    evidence = [*c2pa.evidence, *metadata.evidence]
    if not metadata.has_any_metadata:
        evidence.append(NO_METADATA_EVIDENCE)

    # C2PA에 적힌 제작 프로그램 이름도 편집 도구인지 확인한다.
    editing_tools = list(metadata.editing_tools)
    tool = _claim_generator_tool(c2pa, editing_tools)
    if tool is not None:
        editing_tools.append(tool)
        evidence.append(f"{tool.source_field}에 편집 도구 {tool.name} 이름이 있습니다.")

    file_info = FileInfo(
        c2pa=c2pa.result,
        generation=metadata.generation,
        editing_tools=editing_tools,
        evidence=evidence,
    )
    return file_info, _confirm(c2pa, metadata)


def _claim_generator_tool(c2pa: C2paFindings, known: list[EditingTool]) -> EditingTool | None:
    """C2PA claim_generator가 아직 목록에 없는 편집 도구면 돌려주고, 아니면 None."""
    name = c2pa.result.claim_generator
    if name is None:
        return None
    tool = match_editing_tool(name, "c2pa:claim_generator")

    # 메타데이터에서 이미 찾은 도구는 다시 담지 않는다.
    if tool is None or any(item.name == tool.name for item in known):
        return None
    return tool


def _confirm(c2pa: C2paFindings, metadata: MetadataFindings) -> Confirmation | None:
    """가장 믿을 만한 근거로 확정 결과를 만든다. AI 사용 기록이 없으면 None."""
    # C2PA 선언이 가장 우선한다(만료된 서명은 basis가 unsigned다). 검증에 실패한 C2PA는 용도와 근거가 비어 있다.
    if c2pa.ai_usage is not None and c2pa.basis is not None:
        return Confirmation(ai_usage=c2pa.ai_usage, basis=c2pa.basis)

    # 서명 없는 근거: XMP의 선언이 있으면 그 용도를 쓴다.
    if metadata.xmp_ai_usage is not None:
        return Confirmation(ai_usage=metadata.xmp_ai_usage, basis="unsigned")

    # 프롬프트나 생성 도구 이름만으로는 생성인지 편집인지 알 수 없다.
    if metadata.generation:
        return Confirmation(ai_usage="unspecified", basis="unsigned")

    # 편집 도구 이름이나 카메라 정보만으로는 확정하지 않는다.
    return None
