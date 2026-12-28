# ai-image-filter-MCP

AI 이미지 탐지 MCP 서버.

설계 문서: [docs/DESIGN.md](docs/DESIGN.md) · 워터마크 시험 기록: [docs/WATERMARK-TEST.md](docs/WATERMARK-TEST.md)

## 진행 상황

- [x] 1계층: 메타데이터, C2PA, 생성 프롬프트 확인
- [x] 2계층 공개 워터마크(SD v1, SDXL, FLUX) 탐지
- [x] 2계층 로컬 주파수 검사 및 제거 정황 분석 ([기준 등록](../README.md#로컬-워터마크-검사))
- [ ] AI 모델, AI 재생성 흔적 탐지
- [x] 테스트 웹사이트 (1계층 결과 확인)
- [ ] URL 입력, MCP 서버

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

명령으로 이미지 한 장 확인하기:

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
