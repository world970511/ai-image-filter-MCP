"""DESIGN 10절 "1계층" 표의 각 행과 로컬 탐지기 연결을 검증한다.

이미지와 인증서는 모두 코드로 만든다.
"""

import io
import json

import pytest
from PIL import Image, PngImagePlugin

from src.pipeline import analyze_bytes, limitations, runner
from src.schemas import DetectorResult
from tests.provenance.c2pa_factory import action, make_signer_material, sign_png

# WebUI가 남기는 형식의 예
WEBUI = "a red fox\nSteps: 20, Sampler: Euler a, CFG scale: 7, Seed: 1"


@pytest.fixture(scope="module")
def material():
    """테스트용 인증서 묶음을 한 번만 만든다."""
    return make_signer_material()


@pytest.fixture(scope="module")
def ai_png(material):
    """처음 만들 때 AI를 썼다고 서명한 PNG."""
    return sign_png(material, [action("c2pa.created", "trainedAlgorithmicMedia")])


def text_png(**texts: str) -> bytes:
    """키워드별 텍스트를 가진 작은 PNG를 만든다."""
    info = PngImagePlugin.PngInfo()
    for key, value in texts.items():
        info.add_text(key, value)
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, "PNG", pnginfo=info)
    return buffer.getvalue()


def exif_jpeg(tags: dict[int, str]) -> bytes:
    """EXIF 태그를 담은 작은 JPEG를 만든다."""
    exif = Image.Exif()
    exif.update(tags)
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, "JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def tamper(data: bytes) -> bytes:
    """픽셀 데이터 한 바이트를 뒤집어 서명을 깨뜨린다."""
    changed = bytearray(data)
    changed[changed.rfind(b"IDAT") + 20] ^= 255
    return bytes(changed)


def assert_not_confirmed(report) -> None:
    """확정하지 않은 리포트의 공통 조건(세 탐지기, 외부 사이트, 한계 안내)을 확인한다."""
    assert report.status == "needs_judgment"
    assert report.confirmation is None
    assert [d.detector for d in report.detectors] == ["watermark", "ai_model", "regeneration"]
    watermark, *remaining = report.detectors
    assert (watermark.status, watermark.skip_reason, watermark.probability) == (
        "skipped", "unsupported_size", None,
    )
    assert all(
        (d.status, d.skip_reason, d.probability) == ("skipped", "engine_disabled", None)
        for d in remaining
    )
    assert [c.url for c in report.optional_checks] == ["https://synthid.com/"]
    for message in (
        limitations.NO_RECORD,
        limitations.WATERMARK_LIMITATION,
        limitations.ENGINE_DISABLED,
    ):
        assert message in report.limitations
    assert report.agent_guidance == [runner.GUIDE_NEEDS_JUDGMENT]


def test_trusted_generated(material, ai_png, monkeypatch):
    """1행: 신뢰 서명자의 AI 생성 선언은 확정하고 탐지기를 호출하지 않는다."""

    def fail(data: bytes):
        """확정인데 2계층이 호출되면 테스트를 실패시킨다."""
        raise AssertionError("탐지기를 호출하면 안 됩니다.")

    monkeypatch.setattr(runner, "detect_watermark", fail)

    report = analyze_bytes(ai_png, "local", material.trust_anchors_pem)

    assert report.status == "confirmed"
    assert (report.confirmation.ai_usage, report.confirmation.basis) == (
        "generated",
        "signed_trusted",
    )
    assert report.detectors == [] and report.optional_checks == []
    assert report.limitations == []
    assert runner.GUIDE_UNTRUSTED not in report.agent_guidance


def test_untrusted_signer(ai_png):
    """2행: 신뢰 목록에 없는 서명자는 signed_untrusted이며 한계를 알린다."""
    report = analyze_bytes(ai_png, "remote")

    assert report.status == "confirmed"
    assert report.confirmation.basis == "signed_untrusted"
    assert report.limitations == [limitations.UNTRUSTED_BASIS]
    assert runner.GUIDE_UNTRUSTED in report.agent_guidance


def test_signed_ai_edit(material):
    """3행: C2PA에 AI 편집이 명시되면 edited로 확정한다."""
    data = sign_png(
        material,
        [
            action("c2pa.created", "digitalCapture"),
            action("c2pa.edited", "compositeWithTrainedAlgorithmicMedia"),
        ],
    )

    report = analyze_bytes(data, "local", material.trust_anchors_pem)

    assert report.status == "confirmed"
    assert report.confirmation.ai_usage == "edited"


@pytest.mark.parametrize(
    "texts, prompt",
    [
        ({"parameters": WEBUI}, "a red fox"),
        ({"workflow": json.dumps({"nodes": [{"type": "KSampler"}]})}, None),
        (
            {
                "workflow": json.dumps({"nodes": [{"type": "KSampler"}]}),
                "prompt": json.dumps(
                    {"1": {"class_type": "CLIPTextEncode", "inputs": {"text": "a castle"}}}
                ),
            },
            "a castle",
        ),
    ],
    ids=["webui", "comfy-workflow", "comfy-workflow-and-prompt"],
)
def test_prompt_png(texts, prompt):
    """4행: WebUI·ComfyUI 기록은 unspecified·unsigned로 확정하고 프롬프트를 꺼낸다."""
    report = analyze_bytes(text_png(**texts), "web")

    assert report.status == "confirmed"
    assert (report.confirmation.ai_usage, report.confirmation.basis) == ("unspecified", "unsigned")
    prompts = [g.prompt for g in report.file_info.generation if g.prompt]
    assert prompts == ([prompt] if prompt else [])
    assert report.limitations == [limitations.UNTRUSTED_BASIS]


def test_non_webui_parameters():
    """5행: WebUI 형식이 아닌 parameters는 확정하지 않는다."""
    assert_not_confirmed(analyze_bytes(text_png(parameters="just settings"), "local"))


def test_description_only():
    """6행: 설명 필드의 'Claude Monet'으로는 확정하지 않는다."""
    report = analyze_bytes(text_png(Description="Claude Monet"), "local")

    assert_not_confirmed(report)
    assert report.file_info.editing_tools == []


def test_photoshop_only():
    """7행: Photoshop 이름만 있으면 확정하지 않고 편집 도구로 알린다."""
    report = analyze_bytes(exif_jpeg({0x0131: "Adobe Photoshop 26.0"}), "local")

    assert_not_confirmed(report)
    assert [t.name for t in report.file_info.editing_tools] == ["Adobe Photoshop"]
    assert limitations.AI_EDITING_TOOL in report.limitations


def test_broken_signature(material, ai_png):
    """8행: 깨진 서명은 확정하지 않고 검증 실패만 기록한다."""
    report = analyze_bytes(tamper(ai_png), "local", material.trust_anchors_pem)

    assert_not_confirmed(report)
    assert report.file_info.c2pa.status == "invalid"
    assert not report.file_info.c2pa.declares_ai
    assert report.file_info.c2pa.actions == []
    assert limitations.C2PA_INVALID in report.limitations


def test_camera_exif_only():
    """9행: 카메라 EXIF만 있으면 확정하지 않는다."""
    report = analyze_bytes(exif_jpeg({0x010F: "Canon", 0x0110: "EOS R5"}), "local")

    assert_not_confirmed(report)
    assert report.file_info.generation == []


def test_camera_signature_only(material):
    """9행: 카메라의 C2PA 서명만 있으면 확정하지 않는다."""
    data = sign_png(material, [action("c2pa.created", "digitalCapture")])

    report = analyze_bytes(data, "local", material.trust_anchors_pem)

    assert_not_confirmed(report)
    assert report.file_info.c2pa.status == "trusted"


def test_remote_manifest(material):
    """이미지 밖에만 C2PA가 있으면 확정하지 않고, 변조가 아니라 미확인으로 알린다."""
    data = sign_png(
        material,
        [action("c2pa.created", "trainedAlgorithmicMedia")],
        remote_url="https://example.invalid/m.c2pa",
    )

    report = analyze_bytes(data, "local")

    assert_not_confirmed(report)
    assert limitations.C2PA_REMOTE in report.limitations
    assert limitations.C2PA_INVALID not in report.limitations


def test_expired_signature_is_unsigned_basis(monkeypatch, ai_png):
    """만료된 서명의 AI 선언은 unsigned로 확정하고 만료 사실을 알린다."""
    from src.pipeline import file_info
    from src.provenance import C2paFindings
    from src.schemas import C2paResult

    # 실제 만료 서명은 provenance 테스트가 확인하므로 여기서는 결과를 대신한다.
    result = C2paResult(status="expired", declares_ai=True)
    found = C2paFindings(result, "generated", "unsigned", [])
    monkeypatch.setattr(file_info, "verify_c2pa", lambda *args: found)

    report = analyze_bytes(ai_png, "local")

    assert (report.confirmation.ai_usage, report.confirmation.basis) == ("generated", "unsigned")
    assert report.limitations == [limitations.UNTRUSTED_BASIS, limitations.C2PA_EXPIRED]


def test_no_information_is_reported():
    """아무 정보가 없으면 C2PA와 메타데이터가 없다는 근거를 남긴다."""
    report = analyze_bytes(text_png(), "local")

    assert report.file_info.evidence == [
        "C2PA 출처 정보가 없습니다.",
        "EXIF, XMP, 생성 프롬프트가 없습니다.",
    ]


def test_watermark_evidence_stays_unconfirmed(monkeypatch):
    """로컬 근거는 원본 바이트로 검사하며 AI 사용 확정이나 확률로 바뀌지 않는다."""
    original = text_png()
    result = DetectorResult(
        detector="watermark",
        status="ok",
        evidence=["워터마크 후보 신호를 찾았습니다."],
    )

    def detect(data: bytes) -> DetectorResult:
        """파이프라인이 넘긴 바이트를 확인하고 준비한 탐지 결과를 돌려준다."""
        assert data is original
        return result

    monkeypatch.setattr(runner, "detect_watermark", detect)
    report = analyze_bytes(original, "remote")

    assert report.status == "needs_judgment"
    assert report.confirmation is None
    assert report.detectors[0] == result
    assert report.detectors[0].probability is None


def test_watermark_runs_at_minimum_size():
    """짧은 변이 256픽셀인 단색 PNG는 검사 결과를 확률 없이 제공한다."""
    buffer = io.BytesIO()
    Image.new("RGB", (256, 257), (128, 128, 128)).save(buffer, "PNG")

    report = analyze_bytes(buffer.getvalue(), "web")

    assert report.status == "needs_judgment"
    watermark = report.detectors[0]
    assert watermark.detector == "watermark"
    assert watermark.status == "ok"
    assert watermark.probability is None
    assert watermark.evidence


def test_invalid_c2pa_with_prompt_is_confirmed(ai_png):
    """서명이 깨져도 프롬프트 기록이 있으면 그것으로 확정한다."""
    broken = tamper(ai_png)
    # 마지막 12바이트인 IEND 앞에 텍스트 청크를 끼워 넣는다.
    text = text_png(parameters=WEBUI)
    start = text.index(b"tEXt") - 4
    length = int.from_bytes(text[start : start + 4], "big") + 12
    data = broken[:-12] + text[start : start + length] + broken[-12:]

    report = analyze_bytes(data, "local")

    assert report.file_info.c2pa.status == "invalid"
    assert report.confirmation.basis == "unsigned"
    assert limitations.C2PA_INVALID in report.limitations


def test_xmp_usage_is_used_for_unsigned():
    """서명 없는 근거에서는 XMP DigitalSourceType의 용도를 쓰고 다른 근거도 담는다."""
    packet = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/" '
        'xmlns:ext="http://iptc.org/std/Iptc4xmpExt/2008-02-29/">'
        "<ext:DigitalSourceType>trainedAlgorithmicMedia</ext:DigitalSourceType></x:xmpmeta>"
    )
    info = PngImagePlugin.PngInfo()
    info.add_itxt("XML:com.adobe.xmp", packet)
    info.add_text("parameters", WEBUI)
    buffer = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, "PNG", pnginfo=info)

    report = analyze_bytes(buffer.getvalue(), "local")

    assert (report.confirmation.ai_usage, report.confirmation.basis) == ("generated", "unsigned")
    assert len(report.file_info.generation) == 1
    assert len(report.file_info.evidence) >= 3


@pytest.mark.parametrize(
    "software, expected",
    [(None, ["c2pa:claim_generator"]), ("GIMP 2.10", ["exif:Software"])],
    ids=["from-c2pa", "no-duplicate"],
)
def test_claim_generator_editing_tool(monkeypatch, software, expected):
    """C2PA 제작 프로그램 이름도 편집 도구로 담되 같은 도구는 중복하지 않는다."""
    from src.pipeline import file_info
    from src.provenance import C2paFindings
    from src.schemas import C2paResult

    # 서명 도구의 이름을 바꿀 수 없으므로 C2PA 확인 결과를 대신한다.
    found = C2paFindings(C2paResult(status="valid", claim_generator="GIMP 2.10"), None, None, [])
    monkeypatch.setattr(file_info, "verify_c2pa", lambda *args: found)
    data = exif_jpeg({0x0131: software} if software else {})

    report = analyze_bytes(data, "local")

    assert [t.source_field for t in report.file_info.editing_tools] == expected
    assert report.status == "needs_judgment"
