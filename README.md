# ai-image-filter-MCP

이미지가 AI로 생성되거나 편집됐는지 여러 정황을 모아 확인하는 MCP 서버입니다. 뮤즈, 피클 같은 개인 에이전트 서비스가 호출해서 쓰는 것을 목표로 합니다.

> **개발 중입니다.** 파일 정보 확인, 실험용 로컬 워터마크 검사, 테스트 웹사이트가 동작합니다. MCP 서버는 아직 없습니다.

## 동작 방식

| 계층 | 하는 일 | 결과 | 상태 |
|---|---|---|---|
| 1. 파일 정보 확인 | 메타데이터, C2PA 서명, 생성 프롬프트에서 AI 사용 기록을 찾는다 | 기록이 있으면 AI 생성·편집으로 **확정하고 끝낸다** | 구현됨 |
| 2. AI 탐지 | 공개 워터마크와 등록한 패턴을 찾고, 없으면 주파수 결손을 찾는다 | 근거와 한계를 반환한다 | 실험 단계 |

```mermaid
flowchart LR
    A[이미지] --> B[1계층<br/>파일 정보 확인]
    B --> C{AI 사용 기록이<br/>있는가}
    C -->|있음| D[확정<br/>AI 생성 또는 편집]
    C -->|없음| E[2계층<br/>로컬 워터마크 검사]
    E --> F[분석 근거]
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

테스트 실행:

```powershell
.venv\Scripts\python -m pytest
```

## 저장소 구성

| 경로 | 내용 |
|---|---|
| [`ai-image-filter-MCP/`](ai-image-filter-MCP/) | 분석 파이프라인, 테스트 웹사이트, MCP 서버(예정) |
| [`ai-image-detection-engine/`](ai-image-detection-engine/) | 2계층에서 쓸 AI 탐지 엔진(예정) |
| [`.github/workflows/`](.github/workflows/) | C2PA 공식 신뢰 목록을 매일 확인해 갱신하는 작업 |

## 문서

- [설계 문서](ai-image-filter-MCP/docs/DESIGN.md): 판정 흐름, 결과 형식, 참고문헌
- [워터마크 시험 기록](ai-image-filter-MCP/docs/WATERMARK-TEST.md): 시험한 방법, 탐지율과 오탐률, 한계
- [서버 README](ai-image-filter-MCP/README.md): 명령으로 분석하기, 신뢰 목록 갱신, 폴더 구조

## 로컬 워터마크 검사

파일 정보로 확정되지 않은 JPEG·PNG·WebP에 자동 적용됩니다. 외부 API, 서비스 키, 모델 다운로드가 필요 없습니다. 서버는 검사 이미지를 디스크에 저장하지 않습니다. 기존 선택 링크는 수동 확인용입니다.

### 공개 워터마크

Stable Diffusion v1, SDXL, FLUX의 공식 코드가 심는 공개 워터마크를 별도 설정 없이 찾습니다. [invisible-watermark](https://github.com/ShieldMnt/invisible-watermark)(MIT)의 읽기 방식을 NumPy로 옮겨 `torch`가 필요 없습니다. **ChatGPT와 Gemini가 쓰는 SynthID는 찾지 못합니다.**

사진 23장으로 만든 정답 데이터 92장에서 PNG 원본은 69/69장을 찾았고 오탐은 0/23장이었습니다. 일반 설정의 JPEG에서는 크게 떨어지고, 크기를 바꾸거나 자르면 찾지 못합니다. 실제 생성 이미지로는 아직 확인하지 않았습니다. 변형별 결과는 [워터마크 시험 기록](ai-image-filter-MCP/docs/WATERMARK-TEST.md)에 있습니다.

정답 데이터는 256×256 이상인 사진 폴더로 다시 만들 수 있습니다. 서버 폴더에서 실행하며, 결과는 저장소에 올라가지 않는 `data/`에 둡니다.

```powershell
.venv\Scripts\python -m scripts.watermark_truth build "$HOME\samples\photos" data\my-truth
.venv\Scripts\python -m scripts.watermark_truth evaluate data\my-truth
```

### 등록한 기준과 비교

**GPT와 Gemini를 비교하려면 기준 등록이 필요합니다.** 실제 서비스에서 검증된 기준은 포함하지 않습니다. 출처별로 같은 해상도에서 생성한 서로 다른 원본을 최소 5장씩 별도 폴더에 준비하세요. 반복되는 배경이나 로고가 공통 신호로 잡히지 않도록 다양한 장면을 섞으세요. 아래는 설치 후 서버 폴더에서 실행하는 예입니다.

```powershell
$env:WATERMARK_PROFILE_DIR = "$HOME\watermark-profiles"
.venv\Scripts\python -m src.adapters.calibrate gpt "$HOME\samples\gpt" $env:WATERMARK_PROFILE_DIR
.venv\Scripts\python -m src.adapters.calibrate gemini "$HOME\samples\gemini" $env:WATERMARK_PROFILE_DIR
.venv\Scripts\python -m src.api
```

출처와 해상도마다 한 번 등록합니다. 기준 파일에는 버전, 출처, 해상도, 주파수 좌표만 남습니다. 공통 피크가 부족하면 등록을 거부하며 기존 파일은 덮어쓰지 않습니다. 새 셸에서 실행할 때도 같은 환경 변수를 설정하세요.

결과는 `detectors`의 `watermark.details`에 있습니다.

- `public_match`는 공개 워터마크와 일치한다는 뜻입니다. 누구나 넣을 수 있는 값이라 확정하지 않으며, 제거 검사를 생략합니다.
- `profile_match`는 기준 신호와 유사하다는 뜻입니다. 이때 제거 검사를 생략합니다.
- `not_detected`는 등록된 기준과 불일치, `no_profile`은 해당 해상도 기준이 없다는 의미입니다. 둘 다 결손을 검사합니다.
- `removal.status`가 `suspected`면 같은 기준의 여러 주파수에서 결손이 발견됐습니다. `spectral_anomaly`는 출처를 특정할 수 없는 결손입니다. `no_evidence`도 제거 가능성을 배제하지 않습니다.
- 짧은 변이 256픽셀 미만이거나 질감이 부족하면 판정을 유보합니다.

이 검사는 SynthID 인증 기능이 없습니다. 이미지에 따라 달라지는 신호, 크기 변경, 재압축, 재생성은 놓칠 수 있고, 직물·반복 무늬·일반 보정은 오탐을 일으킬 수 있습니다. 등록에 쓰지 않은 생성물과 실사·편집 사진으로 먼저 검증하세요. 결과만으로 자동 차단하지 마세요.

### 변환된 이미지에서의 검증 한계

[3-Layer Image Filter의 view 데이터 구성](https://world970511.github.io/blog/posts/2026-01-19-3-layers-image-filter.html)을 따라 600×800 JPEG로 통일된 ChatGPT 6장, Gemini 6장, 보정된 실사 6장을 비교했습니다. 생성·편집 여부와 워터마크 보존 여부는 별개입니다. 이 자료에는 워터마크 존재나 강제 제거를 확인한 정답이 없습니다.

18장 모두 반복 피크가 없었습니다. 따라서 기준을 등록하지 않았고, 18장 모두 `no_profile`과 `no_evidence`로 판정을 유보했습니다. 이 결과로 실제 워터마크 탐지율이나 제거 판별 정확도를 추정할 수 없습니다.
