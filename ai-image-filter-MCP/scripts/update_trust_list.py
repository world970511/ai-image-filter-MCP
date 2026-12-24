"""C2PA 공식 신뢰 목록을 내려받아 검사하고, 바뀌었으면 저장소의 파일을 갱신한다.

GitHub Actions(.github/workflows/update-c2pa-trust-list.yml)가 매일 실행한다.
직접 실행할 때: .venv/Scripts/python scripts/update_trust_list.py

목록이 잘못되면 가짜 서명을 신뢰하게 되므로, 검사를 통과하지 못하면 파일을 바꾸지 않고
오류로 끝낸다. 그러면 워크플로가 실패로 표시되어 사람이 확인할 수 있다.
"""

import datetime as dt
import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes

# 공식 목록이 있는 GitHub 저장소와 파일
REPOSITORY = "c2pa-org/conformance-public"
SOURCE_PATH = "trust-list/C2PA-TRUST-LIST.pem"
# 갱신할 파일이 있는 폴더
TRUST_DIR = Path(__file__).resolve().parents[1] / "src" / "provenance" / "trust"

# 비정상 응답을 걸러 내는 기준
MAX_BYTES = 2 * 1024 * 1024
MIN_CERTIFICATES = 10
# 한 번에 이 비율보다 많이 사라지면 자동으로 반영하지 않는다
MAX_REMOVED_RATIO = 0.3


class TrustListError(Exception):
    """받은 목록을 자동으로 반영하면 안 되는 이유."""


def fetch(url: str) -> bytes:
    """https 주소의 내용을 크기 제한 안에서 내려받는다."""
    request = urllib.request.Request(url, headers={"User-Agent": "trust-list-updater"})
    # Actions의 토큰이 있으면 API 호출 한도를 넉넉하게 쓴다. API 주소에만 보낸다.
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise TrustListError("받은 파일이 너무 큽니다.")
    return body


def fetch_latest() -> tuple[bytes, str]:
    """목록 파일의 내용과, 그 파일을 마지막으로 바꾼 커밋 번호를 돌려준다."""
    # 커밋 번호로 파일을 받아야 나중에 어떤 버전이었는지 정확히 확인할 수 있다.
    api = f"https://api.github.com/repos/{REPOSITORY}/commits?path={SOURCE_PATH}&per_page=1"
    commit = json.loads(fetch(api))[0]["sha"]
    raw = f"https://raw.githubusercontent.com/{REPOSITORY}/{commit}/{SOURCE_PATH}"
    return fetch(raw), commit


def read_certificates(pem: bytes) -> dict[str, str]:
    """PEM의 인증서를 {지문: 주체 이름}으로 돌려준다."""
    return {
        cert.fingerprint(hashes.SHA256()).hex(): cert.subject.rfc4514_string()
        for cert in x509.load_pem_x509_certificates(pem)
    }


def validate(new_pem: bytes, old_pem: bytes | None) -> tuple[list[str], list[str]]:
    """새 목록을 검사하고 (추가된 이름, 사라진 이름)을 돌려준다.

    문제가 있으면 TrustListError를 낸다. old_pem이 None이면 비교하지 않는다.
    """
    # 오류 페이지 등이 아니라 실제 인증서 목록인지 확인한다.
    try:
        certificates = x509.load_pem_x509_certificates(new_pem)
    except ValueError as error:
        raise TrustListError("인증서 목록으로 읽을 수 없습니다.") from error
    if len(certificates) < MIN_CERTIFICATES:
        raise TrustListError(f"인증서가 {len(certificates)}개뿐입니다.")

    # 발급 기관이 아닌 인증서는 신뢰의 출발점으로 쓰지 않는다.
    for cert in certificates:
        try:
            is_ca = cert.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        except x509.ExtensionNotFound:
            is_ca = False
        if not is_ca:
            raise TrustListError(f"발급 기관 인증서가 아닙니다: {cert.subject.rfc4514_string()}")

    # 이전 목록과 비교해 갑자기 많이 사라졌으면 사람이 확인하게 한다.
    new = read_certificates(new_pem)
    old = read_certificates(old_pem) if old_pem else {}
    added = sorted(new[key] for key in new.keys() - old.keys())
    removed = sorted(old[key] for key in old.keys() - new.keys())
    if old and len(removed) / len(old) > MAX_REMOVED_RATIO:
        raise TrustListError(f"인증서 {len(old)}개 중 {len(removed)}개가 사라졌습니다.")
    return added, removed


def update(directory: Path = TRUST_DIR) -> bool:
    """목록을 확인해 바뀌었으면 파일을 쓰고 True, 그대로면 False를 돌려준다."""
    target = directory / "C2PA-TRUST-LIST.pem"
    old_pem = target.read_bytes() if target.exists() else None
    new_pem, commit = fetch_latest()

    # 내용이 같으면 날짜만 바뀐 커밋이 매일 생기지 않도록 아무것도 쓰지 않는다.
    if new_pem == old_pem:
        print("신뢰 목록이 최신입니다.")
        return False

    added, removed = validate(new_pem, old_pem)

    # 목록과 함께 출처, 커밋, 라이선스를 남긴다(CC BY 4.0은 출처 표시가 필요하다).
    source = {
        "name": "C2PA Trust List",
        "source": f"https://github.com/{REPOSITORY}/blob/{commit}/{SOURCE_PATH}",
        "commit": commit,
        "license": "CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)",
        "sha256": hashlib.sha256(new_pem).hexdigest(),
        "certificates": len(read_certificates(new_pem)),
        "retrieved_at": dt.datetime.now(dt.timezone.utc).date().isoformat(),
    }
    directory.mkdir(parents=True, exist_ok=True)
    target.write_bytes(new_pem)
    (directory / "SOURCE.json").write_text(
        json.dumps(source, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )

    # 실행 기록에서 무엇이 바뀌었는지 볼 수 있게 한다.
    print(f"신뢰 목록을 갱신했습니다. 추가 {len(added)}개, 삭제 {len(removed)}개")
    for name in added:
        print(f"  + {name}")
    for name in removed:
        print(f"  - {name}")
    return True


if __name__ == "__main__":
    try:
        update()
    except TrustListError as problem:
        sys.exit(f"신뢰 목록을 갱신하지 않았습니다: {problem}")
