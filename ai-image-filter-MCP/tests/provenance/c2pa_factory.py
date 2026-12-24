"""테스트용 인증서와 C2PA 서명 PNG를 실행 중에 만드는 도구.

저장소에 이미지나 키를 넣지 않기 위해 모두 메모리에서 만들며,
개인키를 파일로 저장하지 않는다. 다른 테스트(파이프라인)도 이 파일을 import한다.
"""

import datetime as dt
import io
from dataclasses import dataclass

from c2pa import Builder, C2paSignerInfo, Context, Signer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from PIL import Image

# IPTC DigitalSourceType 값의 공통 앞부분
SOURCE_TYPE_PREFIX = "http://cv.iptc.org/newscodes/digitalsourcetype/"


@dataclass
class SignerMaterial:
    """서명에 필요한 인증서 묶음. 모두 PEM 형식이며 메모리에만 있다."""

    chain: bytes  # 서명 인증서 + 루트 인증서
    private_key: bytes
    trust_anchors_pem: str  # 신뢰 목록으로 넘길 루트 인증서


def _certificate(common_name, issuer=None, issuer_key=None, is_ca=False, lifetime=None):
    """입력한 이름의 인증서와 개인키를 만든다. issuer가 없으면 자체 서명한다.

    lifetime은 지금부터 만료까지의 기간이며 기본값은 30일이다.
    """
    # C2PA가 요구하는 타원곡선 키와 주체 이름을 준비한다.
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Test Org"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )
    signing_key = issuer_key or key
    now = dt.datetime.now(dt.timezone.utc)
    # C2PA 인증서 프로필에 맞는 용도 확장을 붙여야 서명자가 거부되지 않는다.
    builder = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(issuer.subject if issuer else name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + (lifetime or dt.timedelta(days=30)))
        .add_extension(x509.BasicConstraints(is_ca, None), True)
        .add_extension(
            x509.KeyUsage(not is_ca, False, False, False, False, is_ca, is_ca, False, False), True
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(signing_key.public_key()), False
        )
    )
    if not is_ca:
        builder = builder.add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.EMAIL_PROTECTION]), False
        )
    return builder.sign(signing_key, hashes.SHA256()), key


def make_signer_material(lifetime: dt.timedelta | None = None) -> SignerMaterial:
    """새 루트와 서명 인증서를 만들어 서명 재료로 돌려준다. lifetime은 서명 인증서의 수명이다."""
    # 루트를 먼저 만들고 그 키로 서명 인증서를 발급한다.
    root, root_key = _certificate("Test Root", is_ca=True)
    leaf, leaf_key = _certificate("Test Signer", root, root_key, lifetime=lifetime)
    pem = serialization.Encoding.PEM
    return SignerMaterial(
        chain=leaf.public_bytes(pem) + root.public_bytes(pem),
        private_key=leaf_key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ),
        trust_anchors_pem=root.public_bytes(pem).decode(),
    )


def plain_png() -> bytes:
    """C2PA 정보가 없는 작은 PNG를 만든다."""
    # 변조 시험에서 픽셀 데이터가 충분하도록 잡음 이미지를 쓴다.
    buffer = io.BytesIO()
    Image.effect_noise((64, 64), 50).convert("RGB").save(buffer, "PNG")
    return buffer.getvalue()


def action(name: str, source_type: str | None = None) -> dict:
    """action 이름과 DigitalSourceType(마지막 경로)으로 assertion 항목을 만든다."""
    item = {"action": name}
    if source_type:
        item["digitalSourceType"] = SOURCE_TYPE_PREFIX + source_type
    return item


def sign_png(
    material: SignerMaterial,
    actions: list[dict],
    ingredient: bytes | None = None,
    relationship: str = "parentOf",
    remote_url: str | None = None,
) -> bytes:
    """주어진 action(과 선택적 재료 PNG)으로 서명한 PNG 바이트를 돌려준다.

    remote_url을 주면 매니페스트를 이미지에 넣지 않고 주소만 남긴다.
    """
    # 원본 입력을 바꾸지 않도록 복사한 뒤 매니페스트를 구성한다.
    actions = [dict(item) for item in actions]
    if ingredient is not None:
        # 재료를 여는(opened) 또는 배치하는(placed) action에 재료를 연결한다.
        target = "c2pa.opened" if relationship == "parentOf" else "c2pa.placed"
        for item in actions:
            if item["action"] == target:
                item["parameters"] = {"ingredientIds": ["i1"]}
    manifest = {
        "claim_generator_info": [{"name": "test-generator", "version": "1"}],
        "format": "image/png",
        "assertions": [{"label": "c2pa.actions.v2", "data": {"actions": actions}}],
    }

    # 서명기와 빌더는 네이티브 자원이므로 사용 후 닫는다.
    info = C2paSignerInfo(b"es256", material.chain, material.private_key, None)
    with Context.from_dict({"verify": {"remote_manifest_fetch": False, "ocsp_fetch": False}}) as context:
        with Builder(manifest, context=context) as builder, Signer.from_info(info) as signer:
            if ingredient is not None:
                builder.add_ingredient(
                    {
                        "title": "ingredient.png",
                        "relationship": relationship,
                        "label": "i1",
                        "instance_id": "i1",
                    },
                    "image/png",
                    io.BytesIO(ingredient),
                )
            if remote_url is not None:
                builder.set_no_embed()
                builder.set_remote_url(remote_url)
            output = io.BytesIO()
            builder.sign(signer, "image/png", io.BytesIO(plain_png()), output)
            return output.getvalue()
