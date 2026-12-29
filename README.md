# ai-image-filter-MCP

이미지가 AI로 생성되거나 편집됐는지 여러 정황을 모아 확인하는 MCP 서버입니다. 뮤즈, 피클 같은 개인 에이전트 서비스가 호출해서 쓰는 것을 목표로 합니다.

> **개발 중입니다.** 지금은 1계층(파일 정보 확인)과 이를 쓰는 테스트 웹사이트, 리모트 MCP 서버까지 동작합니다. 2계층(AI 탐지)과 리모트 MCP의 인증은 아직 없습니다.

## 동작 방식

| 계층 | 하는 일 | 결과 | 상태 |
|---|---|---|---|
| 1. 파일 정보 확인 | 메타데이터, C2PA 서명, 생성 프롬프트에서 AI 사용 기록을 찾는다 | 기록이 있으면 AI 생성·편집으로 **확정하고 끝낸다** | 구현됨 |
| 2. AI 탐지 | 워터마크, AI 모델, AI 재생성 흔적을 각각 탐지한다 | **탐지기별 확률**을 에이전트에게 돌려준다 | 구현 전 |

```mermaid
flowchart LR
    A[이미지] --> B[1계층<br/>파일 정보 확인]
    B --> C{AI 사용 기록이<br/>있는가}
    C -->|있음| D[확정<br/>AI 생성 또는 편집]
    C -->|없음| E[2계층<br/>AI 탐지 · 구현 전]
    E --> F[탐지기별 확률]
    F --> G[에이전트가 판단]
```

결과를 볼 때 주의할 점:

- AI 사용 기록이 없다고 해서 사람이 만든 이미지라는 뜻은 아닙니다. 기록은 캡처나 재저장만으로도 사라집니다.
- 서명이 없는 기록은 다른 사람이 꾸며 넣을 수 있습니다. 그래서 확정 결과에도 근거의 종류(`basis`)를 함께 알립니다.
- Photoshop처럼 AI 기능이 있는 편집 도구는 이름만으로 확정하지 않고 따로 표기합니다.

## 시작하기

Python 3.11 이상이 필요합니다. 아래 명령은 Windows PowerShell 기준입니다.

```powershell
git clone https://github.com/world970511/ai-image-filter-MCP.git
cd ai-image-filter-MCP\ai-image-filter-MCP
python -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
```

테스트 웹사이트를 실행한 뒤 브라우저에서 <http://localhost:8000>을 엽니다.

```powershell
.venv\Scripts\python -m src.api
```

JPEG, PNG, WebP 이미지를 20 MiB까지 올릴 수 있습니다. 서버는 이 PC에서만 접속되고, 올린 이미지를 저장하지 않습니다.

같은 서버의 <http://localhost:8000/mcp>에서 리모트 MCP 서버도 함께 열립니다. 연결 방법은 [서버 README](ai-image-filter-MCP/README.md#리모트-mcp-서버)에 있습니다.

테스트 실행:

```powershell
.venv\Scripts\python -m pytest
```

## 저장소 구성

| 경로 | 내용 |
|---|---|
| [`ai-image-filter-MCP/`](ai-image-filter-MCP/) | 분석 파이프라인, 테스트 웹사이트, 리모트 MCP 서버 |
| [`ai-image-detection-engine/`](ai-image-detection-engine/) | 2계층에서 쓸 AI 탐지 엔진(예정) |
| [`.github/workflows/`](.github/workflows/) | C2PA 공식 신뢰 목록을 매일 확인해 갱신하는 작업 |

## 문서

- [설계 문서](ai-image-filter-MCP/docs/DESIGN.md): 판정 흐름, 결과 형식, 참고문헌
- [서버 README](ai-image-filter-MCP/README.md): 리모트 MCP 연결, 명령으로 분석하기, 신뢰 목록 갱신, 폴더 구조
