"""테스트 웹사이트와 리모트 MCP 서버: 받은 이미지를 파이프라인에 넘긴다(DESIGN 7, 8).

실행: python -m src.api
판정은 모두 src.pipeline이 한다. 이미지와 결과는 디스크나 로그에 남기지 않는다.
"""

import asyncio
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles

from src.mcp_server import add_remote_mcp
from src.pipeline import InputError, analyze_bytes
from src.pipeline.loader import MAX_BYTES
from src.schemas import EvidenceReport

from .limits import RequestLimiter
from .samples import SAMPLES, make_sample

# 정적 화면 파일이 있는 폴더
FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"

# 모든 응답에 붙이는 보안 헤더. 이미지 속 글자가 스크립트로 실행되는 것을 이중으로 막고,
# 결과가 브라우저 캐시에 남지 않게 한다. blob:은 올린 이미지의 미리보기에 필요하다.
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' blob: data:; object-src 'none'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}

# 이미지를 받는 데 허용하는 시간(초). 일부러 느리게 보내 자리를 차지하는 것을 막는다.
UPLOAD_TIMEOUT = 60

limiter = RequestLimiter()

# 자동 API 문서 화면은 외부 CDN을 쓰므로 끈다.
app = FastAPI(title="ai-image-filter", docs_url=None, redoc_url=None)


@app.middleware("http")
async def add_security_headers(request: Request, call_next) -> Response:
    """모든 응답에 보안 헤더를 붙인다."""
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    return response


async def _read_body(request: Request) -> bytes:
    """요청 본문을 메모리로만 읽는다. 20 MiB를 넘으면 바로 멈추고 413 오류를 낸다."""
    # 폼 업로드(multipart)는 큰 파일을 디스크에 임시로 쓰므로 사용하지 않는다.
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BYTES:
            raise HTTPException(413, "이미지가 20 MiB를 넘어 분석할 수 없습니다.")
    return bytes(body)


@app.post("/analyze")
async def analyze(request: Request) -> EvidenceReport:
    """요청 본문에 담긴 이미지 원본 바이트를 분석해 리포트를 돌려준다."""
    # 한도를 먼저 확인해, 넘친 요청의 이미지는 읽지도 않는다.
    with limiter.slot(request):
        try:
            async with asyncio.timeout(UPLOAD_TIMEOUT):
                data = await _read_body(request)
        except TimeoutError:
            raise HTTPException(408, "이미지를 받는 데 시간이 너무 오래 걸렸습니다.") from None
        if not data:
            raise HTTPException(422, "이미지가 비어 있습니다.")

        # 분석은 CPU를 쓰는 작업이므로 다른 요청이 멈추지 않게 별도 스레드에서 실행한다.
        try:
            return await run_in_threadpool(analyze_bytes, data, "web")
        except InputError as error:
            # InputError의 메시지는 사용자에게 보여도 되는 문장이다.
            raise HTTPException(422, str(error)) from None


@app.get("/samples/{name}")
def sample(name: str) -> Response:
    """화면의 예시 버튼이 쓰는 이미지를 만들어 돌려준다."""
    if name not in SAMPLES:
        raise HTTPException(404, "없는 예시입니다.")
    return Response(make_sample(name), media_type="image/png")


@app.get("/health")
def health() -> dict[str, str]:
    """서버가 켜져 있는지 확인한다."""
    return {"status": "ok"}


# 에이전트가 쓰는 리모트 MCP 서버(/mcp). 사용량은 웹과 합쳐서 센다.
add_remote_mcp(app, limiter)

# 위의 주소에 해당하지 않으면 정적 화면을 돌려준다. 그래서 마지막에 등록한다.
app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
