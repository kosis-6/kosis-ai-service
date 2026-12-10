# askflow — 질문 처리 재설계 (실험 브랜치, 2026-12-05)

질문 처리 코드를 처음부터 다시 짠 실험판입니다. **PR이 아니라 보기용 브랜치**이며, 기존 `/ask` 경로는 건드리지 않았습니다 (아직 연결 안 함).

## 왜 다시 짰나

- 같은 뜻인데 말만 다르면 답이 갈렸다 ("키우는" / "기르는")
- 사전이 문지기라, 사전이 잘못 이으면 뒤가 다 틀렸다
- 코드 규칙(정규식 · 특례)으로 하나를 고치면 다른 것이 깨졌다

방향: **판단은 좋은 LLM에 맡기고, 코드는 산수 · 검사만**. 코드는 LLM의 판단을 고쳐 쓰지 않고, 틀린 곳을 이유와 함께 돌려줘 다시 쓰게 한다. 모든 단계를 LangGraph 그래프 하나로 잇고, 노드 하나 = 파일 하나.

## 파이프라인 (지금 구현된 데까지)

```
사용자 질문
   │
① 갈래 나누기  route        LLM         nodes/route.py · prompts/route.md, route_follow.md
   │  수치 · 표 안내 → 계속 / 되묻기 · 거절 3종 → 끝 (되물은 뒤 답이 오면 원래 질문과 합침)
   ▼
② 검색  search              LLM + 코드  nodes/search.py · prompts/search_slots.md · embed.py
   │  LLM이 질문을 검색어로 고쳐 씀 (사전 펼치기 끔) · 질문 임베딩 bge-m3 (안 되면 HCX)
   │  기존 검색 순위(search.find) 10개 + 임베딩만의 상위 10개 → 후보 최대 20
   ▼
③ 표 고르기  pick            LLM         nodes/pick.py · prompts/pick.md
   │  중심이 될 표 1개 + 다음 후보 5개. none(범위 밖)이면 끝
   ▼
④ 계산 계획  plan ⇄ check    LLM + 코드  nodes/plan.py · prompts/plan.md · plan/
   │  LLM: 다시 쓴 질문 · 필요한 값(무엇 · 어디 · 언제 · 나눔) · 연산 단계 · 보여 줄 것
   │       시점은 정해진 꼴로만 ("작년" → last_year), 연도 계산은 코드가 함
   │  코드 검사(plan/validate.py): 연산 · 인자, 비율 합산 · 단순 평균 금지, 질문에 없는 연도 금지,
   │       후보 표만 사용 … 걸리면 이유를 붙여 다시 씀 (최대 3번). 되묻기 계획이면 끝
   ▼
⑤ 칸 고르기  cells           LLM + 코드  nodes/cells.py · prompts/cells.md, values_rewrite.md
   │  값마다 표의 실제 칸(DB 코드)을 고름:
   │  a 계획의 힌트 표 · 고른 표 → b 다음 후보 5개(동시) → c 남은 값만 검색어를 다시 써서 재검색
   │  a · c 에서 고른 표의 값이 아직 적재되지 않았으면 KOSIS에서 바로 받음 (한 질문 3개까지,
   │       못 받으면 적재 대기열). b 는 받지 않음
   │  코드 검사: 칸 이름 → 코드, 상위 · 하위 칸 겹침, 안 정한 축, 오래된 표 → 걸리면 다시 고름
   ▼
⑥ 계산  compute             코드만      nodes/compute.py · exec/
   │  조회(exec/fetch.py): 시점 꼴 → 실제 시점, DB 읽기, 비공개(X) · 없음(-) 칸, 단위 맞추기,
   │       달별 값만 있는 표의 연도는 그 해 달 값을 더함
   │  연산(exec/run.py + ops_*.py): 연산 48개 (짝짓기 · 순위 · 추이 · 통계 · 판정)
   │  사실 목록(facts): 값 · 단위 · 시점 · 지역 · 출처 · 계산식 · 바꾼 조건 · 빠진 것
   ▼
  (여기까지) ── 다음: ⑦ 답 쓰기 → ⑧ 판정
```

아직 없는 것: 답 문장 쓰기 · 판정 노드, 멀티턴(이어 묻기), `/ask` API · 화면 연결.

## 파일

| 위치 | 내용 |
|---|---|
| `backend/app/askflow/graph.py` | 노드를 잇는 그래프 (`graph.run(질문)`) |
| `backend/app/askflow/state.py` | 그래프 상태 (노드마다 자기 칸만 채움) |
| `backend/app/askflow/llm.py` | LLM 호출 하나로 모음 (OpenAI 호환 서버 → 안 되면 HCX-007 + 주의 문구) |
| `backend/app/askflow/embed.py` | 질문 임베딩 (bge-m3 서버 → 안 되면 HCX) |
| `backend/app/askflow/tables.py` · `table_detail.py` | 표 설명 (표 고르기용 짧은 설명 / 계획 · 칸 고르기용 자세한 설명) |
| `backend/app/askflow/nodes/` | route · search · pick · plan(+check) · cells · compute |
| `backend/app/askflow/plan/` | 연산 목록(ops.py) · 시점 꼴(period.py) · 계획 검사(validate.py) |
| `backend/app/askflow/exec/` | 값 틀(frame) · 짝짓기(align) · 단위 · 반올림(units) · 연산(ops_arith · ops_stat · ops_rank · ops_trend · ops_judge) · 실행(run) · 칸 목록(catalog) · 조회(fetch) |
| `backend/app/askflow/prompts/` | 노드별 프롬프트 (.md) |
| `backend/app/services/search_rules.py` | 기존 검색의 글자 규칙을 이름 붙여 켜고 끌 수 있게 (기본 켬) |
| `backend/app/services/search.py` · `synonyms.py` | 표 순서 고정(ORDER BY) · 규칙 켜고 끄기 연결 |
| `backend/tests/askflow/` | 시험 94개 (LLM · DB 없이, 지어낸 값으로) |

## 돌리는 법

```bash
# backend 에서 (DB · LLM 서버 필요)
python -c "import asyncio; from app.askflow import graph; s = asyncio.run(graph.run('서울 인구')); print(s['facts']['shown'])"
pytest tests/askflow    # LLM · DB 없이
```

| 환경 변수 | 뜻 (없으면) |
|---|---|
| `ASKFLOW_LLM_BASE_URL` · `ASKFLOW_LLM_API_KEY` | LLM 서버 (GEMMA_* 설정) |
| `ASKFLOW_LLM_MODEL` | 모델 (`qwen4-35b-a3b`) |
| `ASKFLOW_LLM_EFFORT` | 생각 정도 덮어쓰기 (노드 기본값) |
| `ASKFLOW_EMBED_URL` | bge-m3 임베딩 API (LLM 주소의 :8000 → :8001) |
| `ASKFLOW_SEARCH_DENSE_ADD` | 검색 후보에 더할 임베딩 상위 수 (10, 0이면 끔) |
| `ASKFLOW_SEARCH_SLOTS` | `new` 새 질문 이해 / `legacy` 기존 방식 (new) |
| `ASKFLOW_TABLE_DETAIL` | 계획에 자세한 표 설명 (1) |

## 정한 것 (요약)

- LLM: 판단 노드는 Qwen4-35B-A3B (GCP vLLM). 닿지 않으면 HCX-007로 넘기고 "모델 연결에 실패해 답변 품질이 보장되지 않습니다"를 붙임
- 사전은 문지기로 쓰지 않음. 검색어 다시 쓰기를 LLM이 함. 검색의 글자 규칙은 유지
- 시점: 'N년 전' · '작년' · '재작년'은 달력 기준, '최근 N년'은 표의 마지막 해부터 N개. 연도 없는 '최신'은 월별 자료가 있으면 최신 달. 표에 없는 시점 하나는 가장 가까운 시점으로 바꾸고 밝힘. 연간 값 없이 달별 값만 있는 표에서 연도 · 연도 범위를 물으면 건수 · 금액은 그 해 달 값을 더하고 (비율 · 지수는 달 값 그대로), 표에 없는 해와 열두 달이 다 있지 않은 해를 밝힘
- 값: 지역 × 시점 × 칸 표 하나로 담고, 두 값은 같은 지역 · 시점끼리 짝지음 (한쪽이 하나면 모든 칸에). 비율은 더하거나 단순 평균하지 않음 (분자 · 분모를 따로 더해 나눔)
- 칸: 비공개(X)는 못 냄, 없음(-)은 더할 때 0. 순위에서 합계 · 소계 · 기타는 칸 고르기 LLM이 표시하고 연산이 뺌 (이름 규칙 없음). 공동 순위는 모두
- 숫자: 반올림은 보여 줄 때만 — 조회값은 공표 자릿수, 비율 · %p 소수 1자리, 배 2자리, 건수 · 인원 정수
- 여러 표: 계획의 값마다 표를 찾음 (고른 표 → 다음 후보 → 남은 값만 재검색)
- 적재 안 된 표: 고른 표 · 재검색으로 고른 표만 질문 중에 받음 (한 질문 3개, 예전 `/ask` 계산 · 동적 지표와 같은 `table_cache.ensure_loaded`). 못 받은 표는 10분 동안 다시 받지 않고 대기열 작업기에 맡김. 표가 새로 적재되면 (바로 받기 · 작업기 · 매일 갱신) 표 정보 캐시를 예전 계산과 같은 때 비움 — 다른 프로세스의 적재는 30초 안에 반영

## 측정 (개발셋, 변형셋 · 테스트셋 안 씀)

판정은 문항마다 질문 · 골든 정답 조건 · 고른 표 · 계획(또는 결과)을 놓고 Claude 하위 작업자가 직접 했고, 일부는 DB 값을 꺼내 확인했다. 판정끼리 흔들림이 있다(같은 계획인데 판정이 바뀐 비율 약 16%).

| 단계 | 결과 |
|---|---|
| ① 갈래 나누기 | 633문항 중 631 맞음, 되묻기 이어 받기 38/38 |
| ②③ 검색 + 표 고르기 (428문항) | 고른 표로 답할 수 있음 80.8%(같은 통계) · 92.3%(기준이 조금 달라도) |
| ② 검색 후보에 임베딩 상위 10개 더함 (279문항) | 골든 표가 후보에 75.6% → 82.8%, 답할 수 있는 표 +10문항 |
| ② 질문 임베딩 | HCX 169ms → bge-m3 서버 13ms (같은 벡터, 코사인 0.99999) |
| ④ 계산 계획 (279문항, 표가 맞은 문항만) | Qwen4 good+minor 91.0% (Gemma 85.0%). 표 단계에서 잃는 문항이 더 많음 |
| ⑤ 값마다 표 찾기 (표 여러 개 필요 27문항) | 답이 나온 문항 3 → 9 (일부 12 · 실패 6) |
| ①~⑥ 끝까지 (8문항 시험 실행) | 골든 정답 수치와 정확히 같음 5, 기준 · 시점 차이 2, 숫자 없이 방향만 1 |

남은 큰 문제: 검색이 골든 표를 후보에 못 넣는 문항(약 13%), 달 · 분기 시점이 필요한 질문, 여러 표 값의 시점 맞추기(지금은 다르다는 것을 밝히기만), 연령 집단 정의, 답 쓰기 · 판정 노드.

확인 대기: 칸 고르기의 '오래된 표' 검사 — 최신을 묻는데 표의 마지막 해가 올해 − 3년보다 이전이면 다시 고르게 하는 숫자 기준 규칙.
