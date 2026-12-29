# ai-image-filter-MCP

AI 이미지 탐지 MCP 서버.

설계 문서: [docs/DESIGN.md](docs/DESIGN.md)

## 진행 상황

- [x] 1계층: 메타데이터, C2PA, 생성 프롬프트 확인
- [ ] 2계층: 워터마크, AI 모델, AI 재생성 흔적 탐지 (지금은 `skipped`로 표시)
- [x] 테스트 웹사이트 (1계층 결과 확인)
- [x] 리모트 MCP 서버 (base64 입력, 인증 없음)
- [ ] URL 입력, 리모트 MCP 인증, 로컬 MCP 서버

## 실행

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m pytest
```

테스트 웹사이트 열기(이 PC에서만 접속 가능). 실행한 뒤 브라우저에서 <http://localhost:8000>을 연다:

```powershell
.venv\Scripts\python -m src.api
```

## 리모트 MCP 서버

테스트 웹사이트를 실행하면 같은 서버의 `http://127.0.0.1:8000/mcp`에서 MCP 서버(Streamable HTTP)도 함께 열린다. 도구는 `analyze_image` 하나이고, 약 3MB 이하의 이미지를 base64로 받는다.

Claude Code에 연결하기:

```powershell
claude mcp add --transport http ai-image-filter http://127.0.0.1:8000/mcp
```

외부에서 접속하게 하려면 Cloudflare 퀵 터널을 먼저 열어 주소를 받는다:

```powershell
cloudflared tunnel --url http://localhost:8000
```

다른 창에서 받은 주소를 `FASTAPI_PUBLIC_URL`에 넣고 서버를 실행한다. 넣지 않으면 외부에서 온 MCP 요청은 421로 거부된다. 에이전트에는 `https://받은-주소/mcp`를 등록한다:

```powershell
$env:FASTAPI_PUBLIC_URL = "https://받은-주소"
.venv\Scripts\python -m src.api
```

> **인증이 없습니다.** 주소를 아는 누구나 호출할 수 있으므로 시험할 때만 열고, 끝나면 터널을 닫으세요.

## 명령으로 분석하기

이미지 한 장 확인하기:

```powershell
.venv\Scripts\python -c "from src.pipeline import analyze_request; from src.schemas import AnalysisRequest; print(analyze_request(AnalysisRequest(image_path=r'이미지 경로'), 'local').model_dump_json(indent=2))"
```

## C2PA 신뢰 목록

[C2PA 공식 신뢰 목록](https://github.com/c2pa-org/conformance-public/tree/main/trust-list)(CC BY 4.0)을 `src/provenance/trust/`에 포함한다. GitHub Actions가 매일 확인해 바뀌었으면 자동으로 커밋한다. 직접 갱신하려면:

```powershell
.venv\Scripts\python scripts/update_trust_list.py
```

## 구조

```
src/
├── api/          # API 엔드포인트
├── mcp_server/   # MCP 서버·도구 정의
├── pipeline/     # 탐지 처리 파이프라인
├── metadata/     # 이미지 메타데이터 분석
├── provenance/   # 출처(provenance) 검증
├── adapters/     # 외부 연동 (detection_engine.py: 탐지 엔진 어댑터)
└── schemas/      # 데이터 스키마
frontend/         # 프론트엔드
docker/           # Docker 설정
tests/mocks/      # 테스트용 목(mock)
```
