"""분석 요청의 사용량을 제한한다(DESIGN 9 레이트 리밋).

횟수는 서버 메모리에만 두며, 접속 주소를 디스크나 로그에 남기지 않는다.
"""

import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException, Request

# 한 접속자가 1분에 보낼 수 있는 요청 수와, 서버 전체가 1분에 받는 요청 수
PER_CLIENT = 20
TOTAL = 120
# 동시에 처리하는 요청 수. 하나가 최대 20 MiB를 쓰므로 메모리 사용량도 제한된다.
MAX_ACTIVE = 4


class RequestLimiter:
    """1분 단위 횟수와 동시 처리 수를 세어 넘치는 요청을 거절한다."""

    def __init__(self) -> None:
        """아무 요청도 받지 않은 상태로 시작한다."""
        self._minute = 0
        self._counts: Counter[str] = Counter()
        self._active = 0

    @contextmanager
    def slot(self, request: Request) -> Iterator[None]:
        """요청 하나를 처리하는 동안 자리를 차지한다. 한도를 넘으면 429나 503 오류를 낸다."""
        # 분이 바뀌면 횟수를 모두 지운다. 접속 주소도 이때 함께 사라진다.
        minute = int(time.monotonic() // 60)
        if minute != self._minute:
            self._minute = minute
            self._counts.clear()

        # 전체 한도에 걸린 요청은 접속자별로 기록하지 않아 목록이 끝없이 커지지 않는다.
        client = _client_key(request)
        if self._counts[client] >= PER_CLIENT or self._counts.total() >= TOTAL:
            raise HTTPException(429, "요청이 너무 많습니다. 1분 뒤에 다시 시도하세요.")
        self._counts[client] += 1

        # 처리 중인 요청이 많으면 기다리게 하지 않고 바로 알린다.
        if self._active >= MAX_ACTIVE:
            raise HTTPException(503, "다른 이미지를 분석하고 있습니다. 잠시 뒤에 다시 시도하세요.")
        self._active += 1
        try:
            yield
        finally:
            self._active -= 1


def _client_key(request: Request) -> str:
    """접속자를 구분하는 주소를 돌려준다."""
    # 터널로 들어온 요청은 모두 이 PC에서 온 것처럼 보이므로 Cloudflare가 적어 준 주소를 쓴다.
    # 서버는 이 PC에서만 접속할 수 있어 외부 요청은 터널로만 오며, 이 값을 꾸민 요청은 Cloudflare가 거부한다.
    forwarded = request.headers.get("cf-connecting-ip")
    return forwarded or (request.client.host if request.client else "unknown")
