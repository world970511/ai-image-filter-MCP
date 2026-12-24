"""C2PA 서명을 검증하고, 서명된 기록에서 AI 사용 선언을 찾는다.

검증에 실패한 매니페스트의 내용은 근거로 쓰지 않는다. 이미지 밖의 원격 매니페스트와
인증서 폐기 정보(OCSP)는 내려받지 않는다. 입력은 메모리에서만 다루며 저장하지 않는다.
"""

import io
import json
from collections import deque
from dataclasses import dataclass
from typing import Any, Literal

from c2pa import C2paError, Context, Reader

from src.schemas import Basis, C2paResult
from src.textutil import clean_text

# 재료 이미지를 거슬러 올라갈 수 있는 최대 단계
MAX_INGREDIENT_DEPTH = 10
# 결과에 담는 action·source type 목록의 최대 개수(조작된 매니페스트 대비)
MAX_LIST_ITEMS = 50
# AI 사용을 뜻하는 DigitalSourceType의 마지막 경로
TRAINED = "trainedAlgorithmicMedia"
COMPOSITE = "compositeWithTrainedAlgorithmicMedia"
# 신뢰 목록에 없는 서명자, 만료된 인증서를 뜻하는 실패 코드. 변조가 아니라 서명자 문제다.
UNTRUSTED = "signingCredential.untrusted"
EXPIRED = "signingCredential.expired"
SIGNER_FAILURES = {UNTRUSTED, EXPIRED}

Usage = Literal["generated", "edited"]


@dataclass
class C2paFindings:
    """C2PA 확인 결과: 검증 상태, AI 사용 용도, 근거의 신뢰 수준, 한국어 설명."""

    result: C2paResult
    ai_usage: Usage | None
    basis: Basis | None
    evidence: list[str]


def _dicts(value: Any) -> list[dict]:
    """목록에서 사전 항목만 골라 돌려준다. 목록이 아니면 빈 목록이다."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _actions(manifest: dict) -> list[tuple[str, str]]:
    """매니페스트의 actions assertion에서 (action 이름, source type 마지막 경로)를 모은다."""
    found = []
    # v1과 v2 assertion만 AI 선언의 근거로 본다.
    for assertion in _dicts(manifest.get("assertions")):
        if str(assertion.get("label")).split("__")[0] not in ("c2pa.actions", "c2pa.actions.v2"):
            continue
        data = assertion.get("data")
        for item in _dicts(data.get("actions") if isinstance(data, dict) else None):
            # source type은 URI이므로 마지막 경로만 비교한다.
            source = str(item.get("digitalSourceType") or "").rstrip("/").rsplit("/", 1)[-1]
            found.append((str(item.get("action") or ""), source))
    return found


def _declared_usage(actions: list[tuple[str, str]]) -> Usage | None:
    """한 매니페스트의 action 목록이 선언한 AI 용도를 돌려준다. 선언이 없으면 None."""
    usages = set()
    for name, source in actions:
        # 처음 만들 때 AI를 썼으면 생성, 이후 작업이나 AI 합성이면 편집이다.
        if source == TRAINED:
            usages.add("generated" if name == "c2pa.created" else "edited")
        elif source == COMPOSITE:
            usages.add("edited")
    # 둘 다 있으면 편집을 우선한다.
    if "edited" in usages:
        return "edited"
    return "generated" if usages else None


def _failure_codes(results: Any) -> set[str]:
    """검증 결과 사전(activeManifest, ingredientDeltas)에서 실패 코드를 모두 모은다."""
    if not isinstance(results, dict):
        return set()
    active = results.get("activeManifest")
    groups = [active.get("failure")] if isinstance(active, dict) else []
    groups += [
        delta["validationDeltas"].get("failure")
        for delta in _dicts(results.get("ingredientDeltas"))
        if isinstance(delta.get("validationDeltas"), dict)
    ]
    return {str(item.get("code")) for group in groups for item in _dicts(group)}


def _ingredient_is_sound(store: dict, owner: str, ingredient: dict) -> bool:
    """재료의 검증 기록에 서명자 문제(비신뢰, 만료) 말고 다른 실패가 없는지 확인한다."""
    # 재료에 저장된 검증 결과(구형 형식은 validation_status)를 확인한다.
    codes = _failure_codes(ingredient.get("validation_results"))
    codes |= {str(item.get("code")) for item in _dicts(ingredient.get("validation_status"))}

    # 이번 검증에서 새로 드러난 차이(ingredientDeltas) 중 이 재료의 것을 더한다.
    uri = f"self#jumbf=/c2pa/{owner}/c2pa.assertions/{ingredient.get('label')}"
    top = store.get("validation_results")
    for delta in _dicts(top.get("ingredientDeltas") if isinstance(top, dict) else None):
        if delta.get("ingredientAssertionURI") == uri and isinstance(
            delta.get("validationDeltas"), dict
        ):
            codes |= {str(i.get("code")) for i in _dicts(delta["validationDeltas"].get("failure"))}

    return codes <= SIGNER_FAILURES


def _find_declarations(store: dict, active: str) -> list[tuple[Usage, str, bool]]:
    """활성 매니페스트부터 재료를 거슬러 AI 선언을 찾는다.

    돌려주는 항목은 (용도, 매니페스트 이름, 재료에서 찾았는지)이다.
    componentOf를 거쳐 찾은 선언은 합성 재료이므로 용도를 edited로 바꾼다.
    """
    manifests = store.get("manifests")
    if not isinstance(manifests, dict):
        return []

    found = []
    # 너비 우선으로 탐색한다. 같은 (매니페스트, 합성 경로 여부)는 한 번만 보아 순환을 막는다.
    queue = deque([(active, 0, False)])
    seen = set()
    while queue:
        label, depth, composed = queue.popleft()
        manifest = manifests.get(label)
        if (label, composed) in seen or not isinstance(manifest, dict):
            continue
        seen.add((label, composed))

        # 자체 선언이 있으면 그 값을 쓰고 더 거슬러 올라가지 않는다.
        usage = _declared_usage(_actions(manifest))
        if usage:
            found.append(("edited" if composed else usage, label, depth > 0))
            continue
        if depth >= MAX_INGREDIENT_DEPTH:
            continue

        # 원본(parentOf)과 합성 재료(componentOf)만 따라가며, 검증에 실패한 재료는 버린다.
        for ingredient in _dicts(manifest.get("ingredients")):
            relationship = ingredient.get("relationship")
            child = ingredient.get("active_manifest")
            if relationship not in ("parentOf", "componentOf") or not isinstance(child, str):
                continue
            if _ingredient_is_sound(store, label, ingredient):
                queue.append((child, depth + 1, composed or relationship == "componentOf"))
    return found


def _optional_text(value: Any) -> str | None:
    """이미지에서 온 값을 정리해 돌려준다. 값이 없거나 정리 후 비면 None."""
    if not isinstance(value, str):
        return None
    return clean_text(value)[0] or None


def _unique_texts(values: list[str]) -> list[str]:
    """빈 값과 중복을 빼고 정리한 문자열 목록을 순서대로 돌려준다."""
    cleaned = (clean_text(value)[0] for value in values)
    return list(dict.fromkeys(text for text in cleaned if text))[:MAX_LIST_ITEMS]


def _without_content(
    status: Literal["invalid", "not_found", "remote"], message: str
) -> C2paFindings:
    """매니페스트 내용을 담지 않는 결과(검증 실패, 정보 없음, 외부 보관)를 만든다."""
    return C2paFindings(C2paResult(status=status), None, None, [message])


def _invalid() -> C2paFindings:
    """검증 실패 결과를 만든다. 실패 사실만 알리고 내용은 버린다."""
    return _without_content(
        "invalid", "C2PA 출처 정보의 검증에 실패하여 그 내용을 근거로 쓰지 않았습니다."
    )


def _readable_status(
    state: str | None, store: dict
) -> Literal["trusted", "valid", "expired"] | None:
    """검증 상태와 매니페스트 저장소를 받아 내용을 읽어도 되는 상태를 돌려준다. 안 되면 None."""
    if state == "Trusted":
        return "trusted"
    if state == "Valid":
        return "valid"

    # 라이브러리는 만료와 변조를 모두 Invalid로 알린다. 만료 때문에만 실패했으면
    # 변조로 보지 않는다. 다른 실패가 하나라도 섞여 있으면 내용을 믿지 않는다.
    codes = _failure_codes(store.get("validation_results"))
    if EXPIRED in codes and codes <= SIGNER_FAILURES:
        return "expired"
    return None


def _summarize(store: dict, status: Literal["trusted", "valid", "expired"]) -> C2paFindings:
    """내용을 읽어도 되는 매니페스트 저장소에서 결과와 한국어 근거를 만든다."""
    # 활성 매니페스트와 서명 정보를 꺼낸다.
    active = store.get("active_manifest")
    manifests = store.get("manifests")
    manifest = manifests.get(active) if isinstance(manifests, dict) else None
    if not isinstance(manifest, dict):
        return _invalid()
    signature = manifest.get("signature_info")
    signature = signature if isinstance(signature, dict) else {}
    generators = _dicts(manifest.get("claim_generator_info"))

    # AI 선언을 찾고 용도를 합친다. 하나라도 편집이면 편집이다.
    declarations = _find_declarations(store, active)
    usages = {usage for usage, _, _ in declarations}
    ai_usage: Usage | None = None
    if usages:
        ai_usage = "edited" if "edited" in usages else "generated"

    # 신뢰 근거는 활성 매니페스트가 직접 선언하고 서명자도 신뢰 목록에 있을 때만이다.
    # 만료된 서명은 기록이 바뀌어도 라이브러리가 알아채지 못하므로 서명이 없는 것과 같게 본다.
    basis: Basis | None = None
    if ai_usage and status == "expired":
        basis = "unsigned"
    elif ai_usage:
        direct = any(not from_ingredient for _, _, from_ingredient in declarations)
        basis = "signed_trusted" if direct and status == "trusted" else "signed_untrusted"

    # action은 활성 매니페스트 것을, source type은 AI 선언이 발견된 재료의 것까지 담는다.
    actions = _actions(manifest)
    sources = [source for _, source in actions]
    for _, label, from_ingredient in declarations:
        if from_ingredient:
            sources += [s for _, s in _actions(manifests[label]) if s in (TRAINED, COMPOSITE)]

    result = C2paResult(
        status=status,
        declares_ai=ai_usage is not None,
        digital_source_types=_unique_texts(sources),
        actions=_unique_texts([name for name, _ in actions]),
        signer=_optional_text(signature.get("issuer"))
        or _optional_text(signature.get("common_name")),
        claim_generator=_optional_text(generators[0].get("name")) if generators else None,
        signed_at=_optional_text(signature.get("time")),
    )

    # 사람이 읽을 근거를 서명 상태, AI 선언 순서로 적는다.
    signer = result.signer or "알 수 없음"
    if status == "trusted":
        evidence = [f"C2PA 서명이 유효하고 신뢰 목록의 서명자입니다. 서명자: {signer}"]
    elif status == "expired":
        evidence = [
            f"C2PA 서명 인증서가 만료되어 서명을 확인할 수 없습니다. 기록된 서명자: {signer}"
        ]
    else:
        evidence = [f"C2PA 서명은 유효하지만 서명자가 신뢰 목록에 없습니다. 서명자: {signer}"]
    if ai_usage:
        kind = "생성" if ai_usage == "generated" else "편집"
        where = "" if any(not f for _, _, f in declarations) else "재료 이미지의 "
        evidence.append(f"{where}C2PA 기록에 AI {kind} 사용이 명시되어 있습니다.")
    else:
        evidence.append("C2PA 기록에 AI 사용 선언이 없습니다.")

    return C2paFindings(result, ai_usage, basis, evidence)


def verify_c2pa(
    data: bytes, mime_type: str, trust_anchors_pem: str | None = None
) -> C2paFindings:
    """이미지 바이트의 C2PA 정보를 검증하고 AI 사용 선언을 확인한다.

    입력은 원본 바이트, MIME 형식, 선택적 신뢰 앵커(PEM)이고, C2paFindings를 돌려준다.
    """
    # 외부 통신 없이 신뢰 검사까지 수행하도록 설정한다.
    settings: dict[str, Any] = {
        "verify": {"verify_trust": True, "remote_manifest_fetch": False, "ocsp_fetch": False}
    }
    if trust_anchors_pem:
        settings["trust"] = {"trust_anchors": trust_anchors_pem}

    # 설정 오류는 이미지 문제가 아니므로 아래의 예외 처리 밖에서 만든다.
    with Context.from_dict(settings) as context:
        try:
            with Reader(mime_type, io.BytesIO(data), context=context) as reader:
                store = json.loads(reader.json())
                # 변조 등으로 믿을 수 없는 상태면 내용을 쓰지 않는다.
                status = _readable_status(reader.get_validation_state(), store)
                if status is None:
                    return _invalid()
        except C2paError.ManifestNotFound:
            return _without_content("not_found", "C2PA 출처 정보가 없습니다.")
        except C2paError as error:
            # 매니페스트가 외부 서버에 있고 내려받지 않은 경우다. 이 버전은 전용 예외 없이
            # 'Remote:'로 시작하는 메시지로 알린다. 주소는 이미지에서 온 값이라 담지 않는다.
            if isinstance(error, C2paError.RemoteManifest) or str(error).startswith("Remote:"):
                return _without_content(
                    "remote", "C2PA 출처 정보가 이미지 밖에 있어 확인하지 않았습니다."
                )
            # 손상된 파일이나 읽을 수 없는 매니페스트는 검증 실패로 본다.
            return _invalid()

    return _summarize(store, status)
