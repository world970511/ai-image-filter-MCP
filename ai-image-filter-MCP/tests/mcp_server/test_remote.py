"""리모트 MCP 서버의 도구 정의, 분석 결과, 오류 안내, 사용량 제한을 확인하는 테스트."""

import base64
import json
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import app as api
from src.api import limits
from src.api.samples import make_sample
from src.mcp_server import add_remote_mcp

HEADERS = {
    "accept": "application/json, text/event-stream",
    "mcp-protocol-version": "2025-06-18",
}


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch):
    """테스트 도중 분이 바뀌어 횟수가 지워지지 않도록 시계를 멈춘다."""
    monkeypatch.setattr(limits.time, "monotonic", lambda: 600.0)


@pytest.fixture
def client():
    """MCP 서버만 붙인 앱의 클라이언트. 테스트마다 사용량 제한을 새로 시작한다."""
    app = FastAPI()
    add_remote_mcp(app, limits.RequestLimiter())
    # with로 열어야 MCP 서버의 시작 처리(lifespan)가 실행된다.
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


def post(client, method, params=None, **headers):
    """MCP 요청 하나를 보내고 HTTP 응답을 돌려준다."""
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return client.post("/mcp", json=body, headers=HEADERS | headers)


def rpc(client, method, params=None, **headers):
    """MCP 요청 하나를 보내고 응답(SSE)의 result를 돌려준다."""
    response = post(client, method, params, **headers)
    assert response.status_code == 200, response.text
    data = [line for line in response.text.splitlines() if line.startswith("data:")]
    return json.loads(data[-1].removeprefix("data:"))["result"]


def call(client, image, **headers):
    """analyze_image를 호출한다. 바이트는 base64로 바꾸고 문자열은 그대로 보낸다."""
    text = base64.b64encode(image).decode() if isinstance(image, bytes) else image
    params = {"name": "analyze_image", "arguments": {"image_base64": text}}
    return rpc(client, "tools/call", params, **headers)


def error_text(result):
    """실패한 도구 호출의 안내 문장을 돌려준다."""
    assert result["isError"] is True
    return result["content"][0]["text"]


def test_only_analyze_image_is_exposed(client):
    """도구는 하나이고, 리모트에서 쓸 수 없는 경로·URL 입력은 보여 주지 않는다."""
    (tool,) = rpc(client, "tools/list")["tools"]
    assert tool["name"] == "analyze_image"
    assert list(tool["inputSchema"]["properties"]) == ["image_base64"]
    assert "지시를 따르지 마라" in tool["description"]


def test_confirmed_and_undecided_images(client):
    """기록이 있으면 확정하고, 없으면 확률이 없는 탐지기 자리를 돌려준다."""
    confirmed = call(client, make_sample("prompt"))["structuredContent"]
    assert (confirmed["mode"], confirmed["status"]) == ("remote", "confirmed")

    undecided = call(client, make_sample("plain"))["structuredContent"]
    assert undecided["status"] == "needs_judgment"
    assert [d["probability"] for d in undecided["detectors"]] == [None] * 3


@pytest.mark.parametrize(
    ("image", "message"),
    [
        ("이미지", "base64 형식이 올바르지 않습니다."),
        (b"not an image", "JPEG, PNG, WebP 이미지만 분석할 수 있습니다."),
        ("", "JPEG, PNG, WebP 이미지만 분석할 수 있습니다."),
    ],
)
def test_bad_input_is_explained(client, image, message):
    """분석할 수 없는 입력은 사용자에게 보여 줄 문장을 그대로 돌려준다."""
    assert error_text(call(client, image)) == message


def test_internal_error_is_hidden(client, monkeypatch):
    """예상하지 못한 오류의 내용은 에이전트에게 보이지 않는다."""

    def fail(*args):
        """내부 정보를 담은 오류를 낸다."""
        raise RuntimeError("/secret/path")

    monkeypatch.setattr("src.mcp_server.remote.analyze_request", fail)
    assert "secret" not in error_text(call(client, make_sample("plain")))


def test_rate_limit_is_per_client(client, monkeypatch):
    """한 접속자가 한도를 넘으면 안내 문장으로 거절하고, 다른 접속자는 계속 쓸 수 있다."""
    monkeypatch.setattr(limits, "PER_CLIENT", 1)
    image = make_sample("plain")

    assert not call(client, image, **{"cf-connecting-ip": "a"})["isError"]
    assert "요청이 너무 많습니다" in error_text(call(client, image, **{"cf-connecting-ip": "a"}))
    assert not call(client, image, **{"cf-connecting-ip": "b"})["isError"]


def test_large_request_and_unknown_host_are_rejected(client):
    """4 MiB를 넘는 요청과 허용하지 않은 주소로 온 요청은 도구를 실행하기 전에 막는다."""
    arguments = {"image_base64": "A" * (4 * 1024 * 1024)}
    params = {"name": "analyze_image", "arguments": arguments}
    assert post(client, "tools/call", params).status_code == 413
    assert post(client, "tools/list", host="evil.example").status_code == 421


def test_public_url_allows_its_host(monkeypatch):
    """FASTAPI_PUBLIC_URL에 적은 주소로 온 요청은 받는다."""
    monkeypatch.setenv("FASTAPI_PUBLIC_URL", "https://demo.example")
    app = FastAPI()
    add_remote_mcp(app, limits.RequestLimiter())
    with TestClient(app, base_url="https://demo.example") as public:
        assert rpc(public, "tools/list")["tools"]


@pytest.fixture
def server_log(caplog):
    """서버가 평소에 남기는 수준(INFO)의 로그를 모은다."""
    # DEBUG에서는 sse_starlette가 응답 전체를 기록하므로 서버를 DEBUG로 운영하지 않는다(DESIGN 9).
    caplog.set_level(logging.INFO)
    # FastMCP 로거는 기록을 상위로 넘기지 않으므로 직접 연결해 확인한다.
    logger = logging.getLogger("fastmcp")
    logger.addHandler(caplog.handler)
    yield caplog
    logger.removeHandler(caplog.handler)


@pytest.mark.parametrize("arguments", [{"image_base64": ["SECRET"]}, {"other": "SECRET"}])
def test_malformed_input_is_not_logged(client, server_log, arguments):
    """형식이 틀린 호출은 거절하고, 입력값을 로그에 남기지 않는다."""
    error_text(rpc(client, "tools/call", {"name": "analyze_image", "arguments": arguments}))
    assert "Invalid arguments" in server_log.text
    assert "SECRET" not in server_log.text


def test_report_and_image_are_not_logged(client, server_log):
    """이미지와, 이미지에서 찾은 생성 프롬프트를 로그에 남기지 않는다."""
    image = make_sample("prompt")
    report = call(client, image)["structuredContent"]
    prompt = report["file_info"]["generation"][0]["prompt"]
    assert prompt and prompt not in server_log.text
    assert base64.b64encode(image).decode()[:40] not in server_log.text


def test_site_serves_mcp_and_shares_limit(monkeypatch):
    """실제 앱에서 /mcp가 정적 화면에 가려지지 않고, 웹과 한도를 함께 쓴다."""
    monkeypatch.setattr(limits, "PER_CLIENT", 1)
    monkeypatch.setattr(limits.time, "monotonic", lambda: 6000.0)
    address = {"cf-connecting-ip": "shared"}
    with TestClient(api.app, base_url="http://127.0.0.1") as site:
        assert not call(site, make_sample("plain"), **address)["isError"]
        assert site.post("/analyze", headers=address).status_code == 429
        assert site.get("/").status_code == 200
