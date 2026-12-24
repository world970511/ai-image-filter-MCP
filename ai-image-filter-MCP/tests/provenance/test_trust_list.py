"""포함된 공식 신뢰 목록과 갱신 스크립트의 안전 검사를 확인하는 테스트.

네트워크에 접속하지 않도록 내려받기 함수를 바꿔 끼운다.
"""

import hashlib
import json

import pytest
from cryptography import x509

from scripts import update_trust_list as updater
from src.provenance import load_official_anchors, verify_c2pa
from src.provenance.trust_list import OFFICIAL_LIST_PATH

from .c2pa_factory import action, make_signer_material, sign_png


@pytest.fixture(scope="module")
def roots():
    """서로 다른 루트 인증서 12개(PEM)를 만든다."""
    return [make_signer_material().trust_anchors_pem.encode() for _ in range(12)]


def test_bundled_list_matches_its_source_record():
    """포함된 목록이 출처 기록의 해시, 개수와 맞고 갱신 기준을 통과한다."""
    pem = OFFICIAL_LIST_PATH.read_bytes()
    source = json.loads((OFFICIAL_LIST_PATH.parent / "SOURCE.json").read_text(encoding="utf-8"))

    assert hashlib.sha256(pem).hexdigest() == source["sha256"]
    assert len(x509.load_pem_x509_certificates(pem)) == source["certificates"]
    updater.validate(pem, None)


def test_official_list_does_not_trust_unknown_signer():
    """공식 목록을 써도 목록에 없는 서명자는 신뢰하지 않는다."""
    data = sign_png(make_signer_material(), [action("c2pa.created", "trainedAlgorithmicMedia")])

    assert verify_c2pa(data, "image/png", load_official_anchors()).result.status == "valid"


def test_validate_reports_changes(roots):
    """추가되고 사라진 인증서를 알려 준다."""
    added, removed = updater.validate(b"".join(roots[1:]), b"".join(roots[:11]))

    assert len(added) == 1 and len(removed) == 1


def test_validate_rejects_bad_lists(roots):
    """인증서가 아니거나, 너무 적거나, 갑자기 많이 줄거나, 발급 기관이 아니면 거부한다."""
    # 서명용 인증서는 발급 기관이 아니다(chain의 첫 번째 인증서).
    leaf = make_signer_material().chain.split(b"-----END CERTIFICATE-----")[0]
    leaf += b"-----END CERTIFICATE-----\n"
    old = b"".join(roots) + b"".join(
        make_signer_material().trust_anchors_pem.encode() for _ in range(6)
    )

    for new, previous in (
        (b"<html>404</html>", None),
        (roots[0], None),
        (b"".join(roots), old),  # 18개 중 6개가 사라짐
        (b"".join(roots) + leaf, None),
    ):
        with pytest.raises(updater.TrustListError):
            updater.validate(new, previous)


def test_update_writes_only_when_changed(tmp_path, monkeypatch, roots):
    """처음과 바뀐 때만 쓰고, 거부된 목록은 기존 파일을 건드리지 않는다."""
    current = b"".join(roots)
    monkeypatch.setattr(updater, "fetch_latest", lambda: (current, "a" * 40))
    target = tmp_path / "C2PA-TRUST-LIST.pem"

    assert updater.update(tmp_path) is True
    assert target.read_bytes() == current
    assert updater.update(tmp_path) is False

    # 잘못된 응답이 오면 이전 목록이 그대로 남아야 한다.
    monkeypatch.setattr(updater, "fetch_latest", lambda: (b"<html>", "b" * 40))
    with pytest.raises(updater.TrustListError):
        updater.update(tmp_path)
    assert target.read_bytes() == current
