# KOSIS AI 통계 서비스

**통계표를 몰라도 질문 하나로 KOSIS 인구 통계를 찾고, 계산하고, 출처까지 확인하는 AI 챗봇입니다.**

[![CI/CD](https://github.com/kosis-6/kosis-ai-service/actions/workflows/ci-cd.yml/badge.svg?branch=main)](https://github.com/kosis-6/kosis-ai-service/actions/workflows/ci-cd.yml)

**[서비스 열기](https://like-snake.kro.kr/chat/)** (2026-12-10까지 운영) · [데이터 사전](docs/data_dictionary.md) · [답변 규칙](docs/answer_rules_2026-11-24.md)

한국어로 지역 인구, 출생, 사망, 혼인 등 KOSIS 인구 분야 통계표 2,585개를 조회할 수 있습니다. 통계 질문은 로그인 없이 이용할 수 있고, 지난 대화 조회와 보고서 만들기는 로그인 후 이용할 수 있습니다.

## 기술 스택

### AI · LLM

![HyperCLOVA X](https://img.shields.io/badge/HyperCLOVA%20X-03C75A?style=for-the-badge&logo=naver&logoColor=white) ![Qwen](https://img.shields.io/badge/Qwen-615CED?style=for-the-badge) ![Claude](https://img.shields.io/badge/Claude-D97757?style=for-the-badge&logo=claude&logoColor=white) ![BGE-M3](https://img.shields.io/badge/BGE--M3-FFD21E?style=for-the-badge&logo=huggingface&logoColor=black) ![LangGraph](https://img.shields.io/badge/LangGraph-1C3C3C?style=for-the-badge&logo=langchain&logoColor=white) ![Claude Code](https://img.shields.io/badge/Claude%20Code-D97757?style=for-the-badge&logo=claude&logoColor=white)

### Languages

![Python](https://img.shields.io/badge/Python-3776AB?style=for-the-badge&logo=python&logoColor=white) ![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?style=for-the-badge&logo=typescript&logoColor=white)

### Back-end & Database

![FastAPI](https://img.shields.io/badge/FastAPI-009688?style=for-the-badge&logo=fastapi&logoColor=white) ![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-D71F00?style=for-the-badge&logo=sqlalchemy&logoColor=white) ![Alembic](https://img.shields.io/badge/Alembic-6BA81E?style=for-the-badge) ![Pydantic](https://img.shields.io/badge/Pydantic-E92063?style=for-the-badge&logo=pydantic&logoColor=white) ![pandas](https://img.shields.io/badge/pandas-150458?style=for-the-badge&logo=pandas&logoColor=white) ![Kiwi](https://img.shields.io/badge/Kiwi-4B8BBE?style=for-the-badge) ![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?style=for-the-badge&logo=postgresql&logoColor=white) ![pgvector](https://img.shields.io/badge/pgvector-336791?style=for-the-badge)

### Front-end

![React](https://img.shields.io/badge/React-61DAFB?style=for-the-badge&logo=react&logoColor=black) ![Vite](https://img.shields.io/badge/Vite-646CFF?style=for-the-badge&logo=vite&logoColor=white) ![React Router](https://img.shields.io/badge/React%20Router-CA4245?style=for-the-badge&logo=reactrouter&logoColor=white) ![Recharts](https://img.shields.io/badge/Recharts-22B5BF?style=for-the-badge)

### DevOps & Test

![Docker](https://img.shields.io/badge/Docker-2496ED?style=for-the-badge&logo=docker&logoColor=white) ![AWS EC2](https://img.shields.io/badge/AWS%20EC2-FF9900?style=for-the-badge) ![Google Cloud](https://img.shields.io/badge/Google%20Cloud-4285F4?style=for-the-badge&logo=googlecloud&logoColor=white) ![Caddy](https://img.shields.io/badge/Caddy-1F88C0?style=for-the-badge&logo=caddy&logoColor=white) ![GitHub Actions](https://img.shields.io/badge/GitHub%20Actions-2088FF?style=for-the-badge&logo=githubactions&logoColor=white) ![pytest](https://img.shields.io/badge/pytest-0A9EDC?style=for-the-badge&logo=pytest&logoColor=white) ![Vitest](https://img.shields.io/badge/Vitest-6E9F18?style=for-the-badge&logo=vitest&logoColor=white) ![Ruff](https://img.shields.io/badge/Ruff-D7FF64?style=for-the-badge&logo=ruff&logoColor=black)

### Tools

![Git](https://img.shields.io/badge/Git-F05032?style=for-the-badge&logo=git&logoColor=white) ![GitHub](https://img.shields.io/badge/GitHub-181717?style=for-the-badge&logo=github&logoColor=white) ![uv](https://img.shields.io/badge/uv-DE5FE9?style=for-the-badge&logo=uv&logoColor=white) ![Figma](https://img.shields.io/badge/Figma-F24E1E?style=for-the-badge&logo=figma&logoColor=white)

## 주요 기능

| 기능 | 설명 |
| --- | --- |
| **자연어 통계 조회** | "2024년 서울 출생아 수 알려줘"처럼 물으면 맞는 통계표를 찾아 값을 답합니다. |
| **계산** | 비율, 증감과 증감률, 순위와 상위 N, 합계와 평균, 구성비, 여러 지표 비교를 계산합니다. |
| **이어 묻기** | "부산은?", "10대 20대 30대로 비교해줘"처럼 앞 질문의 조건을 이어받아 답합니다. |
| **되묻기** | 지역이나 조건이 모호하면 선택지를 보여 주고 고르게 합니다. |
| **차트** | 꺾은선, 막대, 원, 지도, 인구 피라미드 등으로 그리고 표로도 바꿔 볼 수 있습니다. |
| **근거 표시** | **이렇게 구했어요** 카드에 출처 통계표, 읽은 칸과 값, 계산 단계, KOSIS 원본 표 링크를 보여 줍니다. |
| **답변 불가 안내** | 원인이나 의견처럼 통계값으로 답할 수 없는 질문은 이유를 밝힙니다. |
| **보고서** | 대화의 답을 골라 보고서로 만들고 PDF로 저장합니다. |
| **데이터 갱신** | 매일 0시 KOSIS 갱신을 확인하고, 적재되지 않은 표는 질문할 때 KOSIS에서 받아 옵니다. 너무 크거나 받지 못한 표는 적재 대기열에 넣어 worker가 받습니다. |

## 사용 방법

### 통계 조회하기

1. **지표·지역·기간을 입력하세요.** “2024년 서울 출생아 수 알려줘”처럼 무엇을, 어디에서, 언제의 기준으로 볼지 적습니다. 지역 확인을 요청받으면 화면에 표시된 선택지에서 고릅니다.
2. **수치와 기준을 확인하세요.** 답 아래 **이렇게 구했어요** 카드에서 어느 통계표의 어떤 칸 값을 읽어 어떻게 계산했는지 확인할 수 있습니다. 통계표 이름 아래의 **KOSIS에서 보기**를 누르면 원본 표가 열립니다.
3. **같은 대화에서 이어 물어보세요.** “부산은?”이라고 입력하면 앞 질문의 연도와 지표를 이어받아 지역을 바꿉니다. 차트를 지원하는 답은 화면의 보기 버튼에서 그래프나 표로 바꿔 볼 수 있습니다.

| 입력할 질문 | 확인할 수 있는 것 |
| --- | --- |
| 부산의 최근 5년 출생아 수를 막대그래프로 보여줘 | 연도별 수치와 막대그래프 |
| 2024년 시도별 혼인 건수 하위 3곳은? | 혼인 건수가 적은 순으로 정렬한 지역과 건수 |
| 2024년 부산의 고령인구 비율은? | 고령인구가 전체 인구에서 차지하는 비율 |

### 보고서를 PDF로 저장하기

1. 로그인한 상태에서 통계 질문을 하거나 **지난 대화**에서 저장된 대화를 엽니다.
2. 아래 방법 중 하나로 그 대화의 답을 골라 보고서를 만듭니다. 고른 답에 그래프(지도 포함)가 있으면 보고서에도 들어갑니다.
3. 미리보기에서 **PDF로 저장**을 누릅니다. 브라우저 인쇄 창의 대상에서 **PDF로 저장**을 선택합니다.

| 방법 | 하는 일 |
| --- | --- |
| 대화 상단의 **보고서** 버튼 | 담을 답을 선택한 뒤 **보고서 만들기**를 누릅니다. 보고서에 담을 수 있는 수치 답변만 목록에 표시됩니다. |
| 대화창에 "보고서 만들어줘" 입력 | 이 대화에서 조회한 결과를 선택지로 보여 줍니다. 여러 개를 골라 보내면 보고서를 만듭니다. |
| 답 아래 보고서 제안 | "지금까지 본 ○○ 통계 N개로 보고서를 만들까요?"에서 **만들기**는 "보고서 만들어줘"와 같고, **고르기**는 상단 **보고서** 버튼과 같습니다. |

### 원하는 답을 받지 못했을 때

| 화면에서 보이는 내용 | 확인할 것 |
| --- | --- |
| 다른 연도나 지역 기준의 수치가 표시됨 | 답변에서 어떤 조건이 바뀌었는지 확인하세요. 출처 표의 조사 대상과 기준 시점도 함께 확인할 수 있습니다. |
| 숫자 대신 통계표가 표시됨 | **KOSIS에서 보기**를 눌러 원본 표에서 제공하는 항목과 기간을 확인하세요. |
| 수치가 비공개이거나 자료가 없다고 안내함 | 답변에 표시된 조건과 사유를 확인하세요. 공개된 다른 기간이나 지역 범위가 필요한 경우 그 조건을 넣어 질문할 수 있습니다. |
| 잠시 후 다시 질문하라는 안내가 나옴 | 잠시 기다린 뒤 같은 질문을 다시 보내세요. |
| 처음 묻는 통계라 답이 늦거나 값을 찾지 못함 | 적재되지 않은 표를 KOSIS에서 받는 중입니다. 큰 표는 적재 대기열에서 받으므로 몇 분 뒤 같은 질문을 다시 보내세요. |
| 연도 값이 달별 값을 더한 값이라고 나옴 | 연간 값 없이 월별 값만 있는 표라 그 해의 달 값을 더했습니다(건수·금액만). 열두 달이 다 있지 않은 해는 답에 밝힙니다. |

통계 수치는 AI가 읽은 질문 조건을 바탕으로 서버가 원본 자료에서 조회하거나 계산합니다. 표마다 조사 대상과 기준 시점이 다를 수 있습니다.

## 동작 방식

- **숫자는 코드가 만듭니다.** LLM은 질문 해석, 표·칸 고르기, 계산 계획, 문장 쓰기를 맡고, 값을 읽고 계산하는 일은 계산 엔진과 결과끼리 계산(코드)이 합니다.
- **답의 숫자를 근거와 대조합니다.** LLM이 쓴 답에 근거에 없는 숫자가 있으면 다시 쓰게 하고, 그래도 맞지 않으면 계산 결과로 만든 정형 문장을 씁니다.
- **계산 과정을 기록 그대로 보여 줍니다.** 답 아래 '이렇게 구했어요' 카드는 LLM이 쓴 설명이 아니라 코드가 실제로 읽은 통계표 · 칸 · 값과 연산 기록으로 만들고, KOSIS 원본 표 링크를 붙입니다.
- **검증한 데이터만 반영합니다.** 적재 파이프라인의 검증을 통과해야 서비스 데이터를 교체합니다.

### 서비스 구성

```mermaid
flowchart LR
    user["사용자 브라우저"] -->|HTTPS| caddy["Caddy"]
    caddy --> api["FastAPI<br/>API · React 화면"]
    api --> db[("PostgreSQL<br/>pgvector")]
    worker["적재 worker"] --> db
    worker -->|"대기열 표 받기 · 0시 갱신 확인"| kosis["KOSIS OpenAPI"]
    api -->|"질문 중 없는 표 받기"| kosis
    api -->|"판단 LLM · 질문 임베딩"| gpu["GPU 서버<br/>Qwen · BGE-M3"]
    api -->|"계산 계획 · 답 쓰기"| claude["Claude"]
    api -->|"갈래 고르기"| jev["JEV"]
    api -.->|"GPU 서버가 안 될 때"| hcx["HyperCLOVA X"]
```

### 질문 처리 흐름

```mermaid
flowchart TD
    q["질문"] --> rep{"보고서 요청인가?"}
    rep -->|예| ragent["보고서 에이전트"]
    rep -->|아니요| route["갈래 고르기 · JEV, 실패하면 Qwen<br/>새 질문 · 이어 묻기 · 되묻기 답 구분"]
    route -->|"인사 · 잡담 · 거절"| writer
    route -->|"개념 · 정의"| dict["지표 사전"]
    route -->|"표 안내"| find["계산 엔진<br/>검색 → 표 고르기"]
    route -->|"통계 수치"| agent["조회 담당 · Qwen"]
    dict --> writer
    find --> writer
    agent <-->|"도구 호출 반복"| tools["지역 확인 · 통계 조회(계산 엔진)<br/>결과끼리 계산 · 차트 · 표 찾기 · 정의 찾기"]
    agent -->|"다 모음 · 되물을 것"| writer["답 쓰기<br/>Claude, 없으면 Qwen<br/>인사 · 잡담은 Qwen 먼저"]
    writer --> check{"근거 대조<br/>코드"}
    check -->|통과| out["답 · 차트 · 출처<br/>대화 상태 저장"]
    check -->|"근거 없는 숫자"| retry["이유를 붙여 한 번 다시 쓰기"]
    retry -->|통과| out
    retry -->|"또 걸림"| fallback["계산 결과로 만든 정형 문장"]
    fallback --> out
```

숫자는 계산 엔진과 결과끼리 계산(코드)에서만 나옵니다. LLM이 쓴 답에 근거에 없는 숫자가 있으면 코드가 걸러 냅니다.

### 계산 엔진 (LangGraph)

```mermaid
flowchart TD
    start([START]) --> search["search<br/>검색 조건 쓰기 · LLM<br/>낱말 점수 + 표 벡터로 표 순위"]
    search --> pick["pick<br/>후보 중 답할 표 고르기 · LLM"]
    pick -->|"표 안내 · 맞는 표 없음"| fin([END])
    pick -->|"표를 고름"| plan["plan<br/>계산 계획 JSON 쓰기 · LLM"]
    plan --> check["check<br/>계획 검사 · 코드"]
    check -->|"걸림: 이유와 함께 다시"| plan
    check -->|"실패"| fin
    check -->|"통과"| cells["cells<br/>값마다 표 · 칸 고르기 · LLM<br/>적재 안 된 표는 KOSIS에서 받기"]
    cells --> compute["compute<br/>DB에서 값 읽기 · 연산 · 코드"]
    compute --> fin
```

### 데이터 파이프라인

```mermaid
flowchart LR
    kosis["KOSIS OpenAPI"] --> collect["수집<br/>scripts.collect_all"]
    collect --> runall["통계값 적재 · pipeline.run_all<br/>전처리 → 검증 → 적재 → 지역 연결"]
    runall --> raw[("통계값<br/>raw")]
    catfile["표 목록 · 메타데이터 파일"] --> build["검색 자료 · pipeline.build_search<br/>표 정보 → 표 묶음 → 표 벡터(BGE-M3)"]
    build --> catalog[("표 정보 · 표 묶음 · 표 벡터<br/>catalog")]
    kosis --> worker["적재 worker<br/>대기열 표 받기 · 0시 갱신 확인"]
    worker --> raw
    kosis --> inline["질문 중 바로 받기 · api<br/>적재 안 된 표"]
    inline --> raw
    inline -.->|"크거나 받지 못함"| worker
```

## 시작하기

### 요구 사항

- Docker, Docker Compose
- 데이터 준비와 개발: [uv](https://docs.astral.sh/uv/), Node.js 22

### 1. 저장소 받기

```bash
git clone https://github.com/kosis-6/kosis-ai-service.git
cd kosis-ai-service
```

### 2. 환경 변수

저장소 맨 위에 `.env`를 만들고 키를 넣습니다. `.env`는 커밋하지 않습니다. 전체 목록은 [환경 변수](#환경-변수)에 있습니다.

```dotenv
POSTGRES_PASSWORD=<DB 비밀번호>
KOSIS_API_KEY=<KOSIS OpenAPI 키>
HCX_API_KEY=<CLOVA Studio 키>
JWT_SECRET_KEY=<32자 이상 임의 문자열>
```

### 3. 실행

```bash
docker compose up -d
```

| 주소 | 내용 |
| --- | --- |
| http://localhost:8000/chat/ | 채팅 화면 |
| http://localhost:8000/docs | API 문서 |

`api`가 뜰 때 DB 마이그레이션(`alembic upgrade head`)을 먼저 실행합니다. `frontend`는 화면을 빌드하고, `frontend/`를 고치면 다시 빌드합니다.

### 4. 데이터 준비

```bash
# 통계값: 팀 공유 파일 backend/data/kosis_processed.zip이 필요합니다
docker compose exec api python -m pipeline.run_all

# 검색 자료: 표 정보, 표 묶음, 표 벡터
docker compose exec api python -m pipeline.build_search

# 서버가 표 정보를 다시 읽도록 재시작
docker compose restart api
```

- KOSIS에서 직접 받으려면 `docker compose exec api python -m scripts.collect_all`로 수집한 뒤 `python -m pipeline.run_all --source collect`로 적재합니다.
- 서버 이미지에는 `sentence-transformers`가 없어, 캐시에 없는 표가 있으면 표 벡터 단계에서 멈춥니다. 그때는 `backend/`에서 `uv run --with sentence-transformers python -m pipeline.build_embeddings`로 캐시를 만든 뒤 `build_search --skip-catalog`로 다시 실행합니다.

### 5. 테스트

```bash
cd backend
uv run pytest -q -m "not needs_data"
uv run ruff check app pipeline scripts tests
uv run ruff format --check app pipeline scripts tests

cd ../frontend
npm ci && npm test && npm run build
```

테스트는 저장소 맨 위 `.env`도 읽습니다. LLM 키나 `ASK_FLOW=integrated`가 들어 있으면 일부 테스트가 실제 LLM을 부르거나 실패하므로, CI와 같은 조건으로 돌리려면 `ASK_FLOW=legacy GEMMA_BASE_URL= HCX_API_KEY= ANTHROPIC_API_KEY=`를 앞에 붙입니다.

### 화면 개발

```bash
cd frontend
npm install
npm run dev
```

http://localhost:5173/chat/ 에서 열리고, 고치면 바로 반영됩니다. API 요청은 8000번 서버로 넘어갑니다. 서버 API를 바꾼 뒤에는 `npm run gen:api`로 API 타입(`src/api/schema.d.ts`)을 다시 만듭니다.

## 환경 변수

| 이름 | 필요할 때 | 설명 |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | 항상 | DB 비밀번호 |
| `KOSIS_API_KEY` | 데이터 수집, 적재 worker, 질문 중 표 받기(api) | KOSIS OpenAPI 키 |
| `HCX_API_KEY` | LLM, 질문 임베딩 | CLOVA Studio 키. HyperCLOVA X는 Qwen 서버가 없거나 응답하지 않을 때 씁니다. |
| `GEMMA_BASE_URL` · `GEMMA_API_KEY` · `GEMMA_MODEL` | 기본 LLM | OpenAI 호환 Qwen 서버의 주소, 키, 모델(기본 `qwen4-35b-a3b`). 이름은 이전 Gemma 서버 때 그대로입니다. |
| `ANTHROPIC_API_KEY` | 통합 흐름 | 계산 계획과 답 쓰기에 Claude를 씁니다. 없으면 Qwen이 합니다. |
| `TYPESAFE_API_KEY` | 통합 흐름 | 갈래 고르기(JEV). 없으면 Qwen이 고릅니다. |
| `ASK_FLOW` | 선택 | 질문 처리 경로: `legacy`(기본), `integrated`(운영), `askflow`(비교 실험) |
| `EMBEDDING_BACKEND` · `EMBEDDING_REMOTE_URL` | 선택 | 질문 임베딩: `clova`(기본), `remote`(GPU 서버 BGE-M3), `local`, `off` |
| `JWT_SECRET_KEY` | 로그인 | 32자 이상 |
| `MAIL_BACKEND` · `SMTP_*` | 회원 가입 메일 | `console`(기본)은 메일을 로그로만 남기고, `smtp`는 실제로 보냅니다. |
| `REFRESH_NIGHTLY` | 선택 | `0`이면 매일 0시 KOSIS 갱신 확인을 끕니다. |

통합 흐름의 기능 스위치(`ASKFLOW_*`)는 [askflow.env.example](askflow.env.example)에 정리되어 있습니다.

## 배포

`main`에 병합하면 GitHub Actions가 서버 테스트와 화면 빌드를 거쳐 운영 서버에 배포합니다. 배포는 SSH로 서버에서 `main`을 받아 `docker compose up -d --build`를 실행합니다.

- **운영 구성:** [compose.prod.yaml](compose.prod.yaml)이 Caddy(HTTPS), 마이그레이션, api, worker, db를 띄웁니다.
- **운영 설정:** 서버의 `.env`를 읽습니다. 운영에서는 `COMPOSE_FILE`, `SITE_ADDRESS`, `ACME_EMAIL`을 더 넣습니다. `compose.prod.yaml`에서 고정한 값은 `.env`보다 우선합니다.

## 프로젝트 구조

```text
kosis-ai-service/
├── backend/
│   ├── app/                         # FastAPI 서버
│   │   ├── agent/                   # 통합 대화 계층과 도구, 복합 계산 계획, 대화형 보고서
│   │   │   ├── planning/            # 계산 대상과 질문 조건을 계획에 반영
│   │   │   └── report/              # 보고서 도구 호출, 실행 결과와 대화 상태
│   │   ├── api/                     # HTTP API 공통 의존성
│   │   │   └── routes/              # 질문·검색·대화 기록·보고서 등 API 경로
│   │   ├── askflow/                 # 계산 엔진(LangGraph): 검색, 표 고르기, 계획, 칸 고르기, 계산
│   │   ├── core/                    # 서버 설정, DB 연결, 인증
│   │   ├── models/                  # 앱·카탈로그·원자료 DB 모델
│   │   ├── prompts/                 # 모델별 지시문
│   │   ├── schemas/                 # API 요청·응답 형식
│   │   └── services/
│   │       ├── accounts/            # 계정, 로그인 세션, 이메일 인증
│   │       ├── ask/                 # 질문 세션과 대화 기록
│   │       │   ├── turns/           # 요청 분기, 대화 상태와 이전 답 요약
│   │       │   ├── followups/       # 이어 묻기 재작성, 조건 상속과 되묻기 응답
│   │       │   └── answers/         # 통계 조회, 표 검색 연결과 답변 조립
│   │       ├── calculation/         # 통계 수치 계산과 계획 실행
│   │       │   ├── plans/           # 복합 계획의 검증, 조회와 단계별 연산
│   │       │   ├── comparisons/     # 지표 간 비교·합산·비율
│   │       │   └── values/          # 지표별 값, 월별·추이·인구이동 계산
│   │       ├── language/            # 기간·연령·한국어 표현 처리
│   │       ├── llm/                 # 모델 호출, 임베딩, 응답 JSON 처리
│   │       ├── observability/       # 처리 단계, 요청 로그, 감사와 보존
│   │       ├── presentation/        # 답변·요약·출처, 수치 표시, 차트
│   │       │   ├── answer_text/     # 수치 단위, 답변 본문과 추이 문장
│   │       │   └── chart/           # 차트 계열과 분류별 표시 데이터
│   │       ├── qa/                  # 질문 해석과 질의응답 서비스 진입점
│   │       │   ├── rules/           # 지표·지역·기간 표현의 파싱 및 확인
│   │       │   └── corrections/     # 지표·범위·기간·측정 대상 조건 보정
│   │       ├── reporting/           # 보고서 생성, 비교, 저장
│   │       │   └── documents/       # 보고서 저장 단위와 서술 내용 검증
│   │       ├── retrieval/           # 통계표 검색과 후보 표 검토
│   │       │   ├── query/           # 검색어의 지역·기간·연령·제외 조건 해석
│   │       │   └── candidates/      # 표 메타데이터, 검색 점수, 조건 확인과 계산 전달
│   │       ├── review/              # 답변 불가 사유와 대안 조건·통계표 안내
│   │       ├── statistics/          # 지표 사전, 원자료 조회와 적재 요청
│   │       │   ├── indicator/       # 지표 정의, 지역·기간 조건, 결과 계산
│   │       │   └── queries/         # 통계표 메타데이터·셀·기간별 수치 조회
│   │       └── table_binding/       # 질문 조건을 통계표 항목·분류에 연결
│   │           ├── rules/           # 구간·지표·분류 조건을 연결하는 공통 규칙
│   │           └── dynamic/         # 동적 조회를 위한 표 구조·이름·기간 처리
│   │               ├── columns/     # 조회할 항목과 분류 칸 선택
│   │               ├── candidates/  # 후보 표 조회, 대안, 선택지와 조회 명세 캐시
│   │               └── calculations/ # 표의 분류별 수치·비율 계산과 결과 구성
│   ├── config/                      # 지표·일상어 사전과 단위 보정 규칙
│   ├── data/
│   │   └── embeddings/              # 임베딩 보정 데이터
│   ├── docker/
│   │   └── postgres/                # PostgreSQL 초기화 SQL
│   ├── eval/                        # 평가 문항과 시나리오
│   │   └── results/                 # 평가·실험 결과
│   ├── migrations/
│   │   └── versions/                # PostgreSQL 스키마 변경 이력
│   ├── notebooks/                   # 임베딩 비교 노트북
│   ├── pipeline/                    # 통계 데이터 전처리·적재·갱신
│   │   ├── families/                # 표의 구성원과 시계열을 패밀리로 연결
│   │   ├── ingestion/               # 원본 CSV 검증과 기존 적재 자료 병합
│   │   └── preprocessing/           # 지역 코드와 수치 단위 표준화
│   ├── scripts/                     # 데이터 수집·평가·점검 명령
│   │   ├── collection/              # KOSIS 수집 요청 분할과 CSV 저장
│   │   └── evaluation/              # 정답 수치 조회와 응답·조건 비교
│   └── tests/                       # 앱 기능과 파이프라인의 백엔드 테스트
├── frontend/
│   ├── public/                      # 공개 정적 파일
│   └── src/
│       ├── admin/                   # 관리자 화면과 API 호출
│       ├── api/                     # 서버 API 스키마와 공통 타입
│       ├── assets/                  # 로고와 마스코트 이미지
│       ├── auth/                    # 인증 요청과 사용자 상태
│       ├── chat/                    # 대화 공통 UI와 API 호출
│       │   ├── answer/              # 답변, 되묻기, 응답 대기 표시
│       │   ├── charts/              # 차트와 표시 형식
│       │   ├── history/             # 대화 기록과 사이드바 상태
│       │   ├── maps/                # 지도 데이터
│       │   └── reports/             # 보고서 작성·미리보기·문서 출력
│       ├── components/              # 공통 UI 컴포넌트
│       ├── pages/                   # 채팅·계정·관리 페이지
│       └── styles/                  # 페이지별 스타일
├── docs/                            # 데이터 사전과 설계·평가 문서
├── deploy/
│   └── systemd/                     # 운영 서버의 작업 스케줄과 서비스 설정
├── .github/workflows/               # 자동 검사와 운영 배포
├── compose.yaml                     # 로컬 개발용 Compose 설정
└── compose.prod.yaml                # 운영용 Compose 설정
```

## 문서

| 문서 | 내용 |
| --- | --- |
| [데이터 사전](docs/data_dictionary.md) | 통계 DB의 스키마 구성과 전처리·적재 방법 |
| [답변 규칙](docs/answer_rules_2026-11-24.md) | 챗봇 답변이 따르는 규칙 |
| [검색 모듈 안내](docs/search_module_guide.md) | 질의 이해, 통계표 탐색, 되묻기 흐름 |
| [askflow 연동 규격](docs/askflow_integration_contract.md) | 대화 계층과 계산 엔진(askflow)의 연동 규격 |
| [평가 계획](docs/evaluation_plan.md) | 골든셋으로 답을 채점하는 방법 |

## 프로젝트 팀

| <a href="https://github.com/Jung-Je"><img src="https://github.com/Jung-Je.png" width="100" alt="Jung-Je"></a> | <a href="https://github.com/eunsgo0223-gif"><img src="https://github.com/eunsgo0223-gif.png" width="100" alt="eunsgo0223-gif"></a> | <a href="https://github.com/jenna-jyyun"><img src="https://github.com/jenna-jyyun.png" width="100" alt="jenna-jyyun"></a> | <a href="https://github.com/sjzzang776"><img src="https://github.com/sjzzang776.png" width="100" alt="sjzzang776"></a> |
| :---: | :---: | :---: | :---: |
| [Jung-Je](https://github.com/Jung-Je) | [eunsgo0223-gif](https://github.com/eunsgo0223-gif) | [jenna-jyyun](https://github.com/jenna-jyyun) | [sjzzang776](https://github.com/sjzzang776) |
| **이정제 (팀장)** | **고은성** | **윤지연** | **최세진** |
| 개발 환경·DB, 질의응답 API와 수치 계산, 검색·되묻기, 화면·배포 | 통계표 메타데이터 정제, 관련 표 묶기, 분류 이름 보정, 되묻기 시나리오 | 전처리 파이프라인, 평가 문항과 자동 채점, 질문 재작성 비교, 첫 채팅 화면 | HCX 검토, 검색 임베딩 개선, 상대 시점·연령 해석, 일상어 사전, 오답 분석 |

## 데이터 출처

통계 데이터는 통계청 [KOSIS 국가통계포털](https://kosis.kr) OpenAPI에서 받습니다. 표마다 조사 대상과 기준 시점이 다를 수 있으니 답변의 출처 표에서 확인하세요.
