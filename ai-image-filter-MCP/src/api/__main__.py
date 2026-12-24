"""테스트 웹사이트를 실행한다: python -m src.api [--port 8000]"""

import argparse

import uvicorn

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AI 이미지 확인 테스트 사이트")
    parser.add_argument("--port", type=int, default=8000)
    port = parser.parse_args().port

    # 이 PC에서만 접속할 수 있는 주소로 연다. 외부 공개는 Cloudflare 터널로만 한다.
    # 접속 기록에는 주소가 남으므로 끈다.
    uvicorn.run("src.api.app:app", host="127.0.0.1", port=port, access_log=False)
