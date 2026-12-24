"""웹 API의 입력 처리, 오류 응답, 보안 헤더와 예시 이미지를 확인하는 테스트."""

import pytest
from fastapi.testclient import TestClient

from src.api import app as api
from src.api import limits
from src.api.samples import SAMPLES, make_sample


@pytest.fixture(autouse=True)
def fresh_limiter(monkeypatch):
    """앞선 테스트의 요청 횟수가 다음 테스트에 남지 않게 한다."""
    monkeypatch.setattr(api, "limiter", limits.RequestLimiter())
    # 테스트 도중 분이 바뀌어 횟수가 지워지지 않도록 시계를 멈춘다.
    monkeypatch.setattr(limits.time, "monotonic", lambda: 600.0)


@pytest.fixture(scope="module")
def client():
    """서버를 띄우지 않고 요청을 보내는 테스트용 클라이언트."""
    return TestClient(api.app)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("prompt", ("unspecified", "unsigned")),
        ("edited", ("edited", "unsigned")),
        ("tool", None),
        ("plain", None),
    ],
)
def test_samples_show_each_result(client, name, expected):
    """예시 이미지를 받아 그대로 올리면 버튼에 적힌 결과가 나온다."""
    image = client.get(f"/samples/{name}")
    assert image.headers["content-type"] == "image/png"

    report = client.post("/analyze", content=image.content).json()

    assert report["mode"] == "web"
    if expected:
        found = report["confirmation"]
        assert (found["ai_usage"], found["basis"]) == expected
    else:
        assert report["status"] == "needs_judgment"
        assert len(report["detectors"]) == 3
    # 편집 도구 예시는 확정하지 않되 AI 기능이 있는 도구임을 알린다.
    tools = [t["has_ai_features"] for t in report["file_info"]["editing_tools"]]
    assert tools == ([True] if name == "tool" else [])


def test_sample_names_match_screen(client):
    """화면의 예시 버튼과 서버의 예시 이름이 같다."""
    page = client.get("/").text
    assert all(f'data-sample="{name}"' in page for name in SAMPLES)
    assert page.count("data-sample=") == len(SAMPLES)
    assert client.get("/samples/unknown").status_code == 404


@pytest.mark.parametrize("body", [b"", b"not an image", make_sample("plain")[:20]])
def test_bad_input_is_explained(client, body):
    """빈 본문, 이미지가 아닌 파일, 잘린 파일은 422와 안내 문장을 돌려준다."""
    response = client.post("/analyze", content=body)
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], str)


def test_too_large_body_is_rejected(client, monkeypatch):
    """길이를 미리 알리지 않는 요청도 상한을 넘으면 413으로 멈춘다."""
    monkeypatch.setattr(api, "MAX_BYTES", 10)
    response = client.post("/analyze", content=iter([b"12345678", b"12345678"]))
    assert response.status_code == 413


def test_rate_limit_is_per_client(client, monkeypatch):
    """한 접속자가 한도를 넘으면 429이고, 다른 접속자는 전체 한도까지 쓸 수 있다."""
    monkeypatch.setattr(limits, "PER_CLIENT", 2)
    monkeypatch.setattr(limits, "TOTAL", 3)

    def send(address):
        """주어진 접속자 주소로 요청하고 상태 코드를 돌려준다."""
        return client.post("/analyze", headers={"cf-connecting-ip": address}).status_code

    # 422는 한도를 통과해 빈 이미지 검사까지 갔다는 뜻이다.
    assert [send("a"), send("a"), send("a")] == [422, 422, 429]
    assert [send("b"), send("c")] == [422, 429]

    # 1분이 지나면 다시 받는다.
    monkeypatch.setattr(limits.time, "monotonic", lambda: 660.0)
    assert send("a") == 422


def test_busy_server_rejects_and_recovers(client, monkeypatch):
    """동시 처리 자리가 없으면 503이고, 오류로 끝난 요청도 자리를 돌려준다."""
    monkeypatch.setattr(limits, "MAX_ACTIVE", 0)
    assert client.post("/analyze").status_code == 503

    monkeypatch.setattr(limits, "MAX_ACTIVE", 1)
    assert [client.post("/analyze").status_code for _ in range(3)] == [422] * 3


@pytest.mark.parametrize("path", ["/", "/app.js", "/style.css", "/health", "/samples/unknown"])
def test_security_headers(client, path):
    """화면, 정적 파일, 오류 응답 모두에 보안 헤더가 붙는다."""
    headers = client.get(path).headers
    assert "default-src 'self'" in headers["content-security-policy"]
    assert headers["cache-control"] == "no-store"
