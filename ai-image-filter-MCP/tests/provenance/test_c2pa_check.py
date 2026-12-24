"""verify_c2pa의 서명 상태 매핑, AI 선언 판별, 재료 추적을 확인하는 테스트.

서명 이미지는 c2pa_factory로 실행 중에 만들며, 만들기 어려운 매니페스트 구조
(순환, 깊이 제한 등)는 JSON 사전으로 내부 함수를 직접 확인한다.
"""

import datetime as dt
import io
import time

import pytest
from PIL import Image

from src.provenance import c2pa_check, verify_c2pa

from .c2pa_factory import SOURCE_TYPE_PREFIX, action, make_signer_material, plain_png, sign_png

TRAINED = "trainedAlgorithmicMedia"
COMPOSITE = "compositeWithTrainedAlgorithmicMedia"


@pytest.fixture(scope="module")
def material():
    """모듈 안에서 함께 쓰는 서명 재료를 만든다."""
    return make_signer_material()


@pytest.fixture(scope="module")
def ai_png(material):
    """AI 생성 선언이 있는 서명 PNG를 만든다."""
    return sign_png(material, [action("c2pa.created", TRAINED)])


def check(data, material=None, mime="image/png"):
    """재료가 주어지면 그 루트를 신뢰 앵커로 넣어 검증한다."""
    anchors = material.trust_anchors_pem if material else None
    return verify_c2pa(data, mime, anchors)


def tamper(data: bytes) -> bytes:
    """픽셀 데이터 한 바이트를 뒤집어 변조한다."""
    changed = bytearray(data)
    changed[changed.rfind(b"IDAT") + 20] ^= 255
    return bytes(changed)


def test_trusted_signer(material, ai_png):
    """신뢰 앵커의 서명자는 trusted이고 서명 정보가 결과에 담긴다."""
    found = check(ai_png, material)
    assert found.result.status == "trusted"
    assert found.result.declares_ai
    assert found.ai_usage == "generated"
    assert found.basis == "signed_trusted"
    assert found.result.signer == "Test Org"
    assert found.result.claim_generator == "test-generator"
    assert found.result.actions == ["c2pa.created"]
    assert found.result.digital_source_types == [TRAINED]
    assert found.evidence


@pytest.mark.parametrize("use_other_anchor", [False, True])
def test_untrusted_signer(ai_png, use_other_anchor):
    """앵커가 없거나 다른 루트면 유효하지만 신뢰할 수 없는 서명이다."""
    other = make_signer_material() if use_other_anchor else None
    found = check(ai_png, other)
    assert found.result.status == "valid"
    assert found.ai_usage == "generated"
    assert found.basis == "signed_untrusted"


@pytest.mark.parametrize(
    ("actions", "expected"),
    [
        ([action("c2pa.created", TRAINED)], "generated"),
        ([action("c2pa.created", "digitalCreation"), action("c2pa.edited", TRAINED)], "edited"),
        ([action("c2pa.created", COMPOSITE)], "edited"),
        ([action("c2pa.created", TRAINED), action("c2pa.edited", COMPOSITE)], "edited"),
    ],
)
def test_declaration_kinds(material, actions, expected):
    """action과 source type의 조합에 따라 생성·편집을 구분한다."""
    found = check(sign_png(material, actions), material)
    assert found.ai_usage == expected
    assert found.basis == "signed_trusted"


def test_camera_declaration_is_not_ai(material):
    """카메라 촬영 선언은 AI 사용이 아니다."""
    found = check(sign_png(material, [action("c2pa.created", "digitalCapture")]), material)
    assert found.result.status == "trusted"
    assert not found.result.declares_ai
    assert found.ai_usage is None and found.basis is None
    assert found.result.digital_source_types == ["digitalCapture"]


def test_tampered_content_is_discarded(material, ai_png):
    """1바이트 변조는 invalid이고 매니페스트 내용을 담지 않는다."""
    found = check(tamper(ai_png), material)
    result = found.result
    assert result.status == "invalid"
    assert not result.declares_ai
    assert result.actions == [] and result.digital_source_types == []
    assert result.signer is result.claim_generator is result.signed_at is None
    assert found.ai_usage is None and found.basis is None
    assert len(found.evidence) == 1


@pytest.fixture(scope="module")
def expired_png():
    """서명한 뒤 인증서가 만료된 AI 생성 PNG를 만든다."""
    # 이미 만료된 인증서로는 서명할 수 없어, 수명이 짧은 인증서로 서명하고 기다린다.
    material = make_signer_material(lifetime=dt.timedelta(seconds=2))
    data = sign_png(material, [action("c2pa.created", TRAINED)])
    time.sleep(3)
    return material, data


def test_expired_certificate_is_not_tampering(expired_png):
    """만료된 서명은 변조로 보지 않되, 신뢰 앵커가 맞아도 서명 없는 근거로 낮춘다."""
    material, data = expired_png
    found = check(data, material)
    assert found.result.status == "expired"
    assert found.ai_usage == "generated"
    assert found.basis == "unsigned"
    assert "만료" in found.evidence[0]


def test_expired_and_tampered_is_invalid(expired_png):
    """만료와 변조가 함께 있으면 내용을 버린다."""
    material, data = expired_png
    found = check(tamper(data), material)
    assert found.result.status == "invalid"
    assert found.ai_usage is None and found.basis is None


def test_remote_manifest_is_not_fetched(material):
    """이미지 밖의 매니페스트는 내려받지 않고, 변조와 구분하며, 주소를 내보내지 않는다."""
    url = "https://example.invalid/manifest.c2pa"
    data = sign_png(material, [action("c2pa.created", TRAINED)], remote_url=url)
    found = check(data, material)
    assert found.result.status == "remote"
    assert found.ai_usage is None and found.basis is None
    assert not any("example" in line for line in found.evidence)


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_no_manifest(fmt):
    """매니페스트가 없는 지원 형식은 not_found이다."""
    buffer = io.BytesIO()
    Image.new("RGB", (9, 9)).save(buffer, fmt)
    found = check(buffer.getvalue(), mime=f"image/{fmt.lower()}")
    assert found.result.status == "not_found"
    assert found.ai_usage is None and found.basis is None


@pytest.mark.parametrize("data", [b"", b"garbage", plain_png()[:40]])
def test_broken_bytes(data):
    """깨진 바이트는 예외 없이 invalid 또는 not_found로 끝난다."""
    found = check(data)
    assert found.result.status in ("invalid", "not_found")
    assert found.ai_usage is None


def test_truncated_signed_image(ai_png):
    """중간에 잘린 서명 이미지는 invalid이다."""
    assert check(ai_png[: len(ai_png) // 2]).result.status == "invalid"


def test_parent_ingredient_inherits_usage(material, ai_png):
    """원본 재료의 생성 선언은 이어받되 근거는 보수적으로 둔다."""
    data = sign_png(material, [action("c2pa.opened")], ingredient=ai_png)
    found = check(data, material)
    assert found.result.status == "trusted"
    assert found.ai_usage == "generated"
    assert found.basis == "signed_untrusted"
    assert found.result.declares_ai
    assert found.result.digital_source_types == [TRAINED]
    assert found.result.actions == ["c2pa.opened"]


def test_component_ingredient_is_edited(material, ai_png):
    """합성 재료의 AI 선언은 편집으로 본다."""
    data = sign_png(
        material,
        [action("c2pa.created", "digitalCapture"), action("c2pa.placed")],
        ingredient=ai_png,
        relationship="componentOf",
    )
    found = check(data, material)
    assert found.ai_usage == "edited"
    assert found.basis == "signed_untrusted"


def test_two_level_parent_chain(material, ai_png):
    """재료의 재료까지 거슬러 올라간다."""
    middle = sign_png(material, [action("c2pa.opened")], ingredient=ai_png)
    data = sign_png(material, [action("c2pa.opened")], ingredient=middle)
    assert check(data, material).ai_usage == "generated"


def test_tampered_ingredient_is_ignored(material, ai_png):
    """검증에 실패한 재료의 선언은 근거로 쓰지 않는다."""
    data = sign_png(material, [action("c2pa.opened")], ingredient=tamper(ai_png))
    found = check(data, material)
    assert found.ai_usage is None and found.basis is None
    assert not found.result.declares_ai


# 아래는 서명 이미지로 만들기 어려운 구조를 사전으로 확인한다.


def manifest(source=None, ingredients=()):
    """선언(선택)과 재료 목록을 가진 매니페스트 사전을 만든다."""
    actions = [{"action": "c2pa.created"}]
    if source:
        actions[0]["digitalSourceType"] = SOURCE_TYPE_PREFIX + source
    return {
        "assertions": [{"label": "c2pa.actions", "data": {"actions": actions}}],
        "ingredients": list(ingredients),
    }


def link(child, relationship="parentOf", failures=()):
    """재료 항목 사전을 만든다."""
    return {
        "active_manifest": child,
        "relationship": relationship,
        "label": "c2pa.ingredient.v3",
        "validation_results": {"activeManifest": {"failure": [{"code": c} for c in failures]}},
    }


def usages(manifests, **extra):
    """'a'에서 시작해 찾은 용도 목록을 돌려준다."""
    store = {"manifests": manifests, **extra}
    return [usage for usage, _, _ in c2pa_check._find_declarations(store, "a")]


def test_cycle_terminates():
    """서로를 재료로 가리키는 순환은 끝나고 결과가 없다."""
    assert usages({"a": manifest(ingredients=[link("b")]), "b": manifest(ingredients=[link("a")])}) == []


@pytest.mark.parametrize(("length", "expected"), [(10, ["generated"]), (11, [])])
def test_depth_limit(length, expected):
    """재료는 10단계까지만 따라간다."""
    names = ["a"] + [f"m{i}" for i in range(1, length + 1)]
    chain = {n: manifest(ingredients=[link(c)]) for n, c in zip(names, names[1:])}
    chain[names[-1]] = manifest(TRAINED)
    assert usages(chain) == expected


def test_other_relationship_is_ignored():
    """parentOf, componentOf가 아닌 재료는 무시한다."""
    store = {"a": manifest(ingredients=[link("b", "inputTo")]), "b": manifest(TRAINED)}
    assert usages(store) == []


@pytest.mark.parametrize(
    ("failures", "expected"),
    [
        (["signingCredential.untrusted"], ["generated"]),
        (["signingCredential.untrusted", "signingCredential.expired"], ["generated"]),
        (["assertion.dataHash.mismatch"], []),
    ],
)
def test_ingredient_failure_codes(failures, expected):
    """서명자 문제(비신뢰, 만료) 말고 다른 실패가 있는 재료는 버린다."""
    store = {"a": manifest(ingredients=[link("b", failures=failures)]), "b": manifest(TRAINED)}
    assert usages(store) == expected


def test_ingredient_delta_failure():
    """최상위 ingredientDeltas의 실패도 해당 재료를 버리게 한다."""
    store = {"a": manifest(ingredients=[link("b")]), "b": manifest(TRAINED)}
    delta = {
        "ingredientAssertionURI": "self#jumbf=/c2pa/a/c2pa.assertions/c2pa.ingredient.v3",
        "validationDeltas": {"failure": [{"code": "assertion.hashedURI.mismatch"}]},
    }
    assert usages(store, validation_results={"ingredientDeltas": [delta]}) == []


def test_strings_are_cleaned():
    """이미지에서 온 문자열은 제어 문자를 지우고 길이를 제한한다."""
    store = {
        "active_manifest": "a",
        "manifests": {
            "a": {
                "claim_generator_info": [{"name": "bad\x00\u202ename"}],
                "signature_info": {"common_name": "x" * 500},
            }
        },
    }
    result = c2pa_check._summarize(store, "valid").result
    assert result.claim_generator == "badname"
    assert result.signer == "x" * 200
