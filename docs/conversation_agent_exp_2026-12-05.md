# 대화 계층(Main Agent) 실험 — 2026-12-05

브랜치 `exp/conversation-agent-1205` · 상태: 프로토타입 (develop 머지 대상 아님, 기본 동작은 바뀌지 않음)

## 무엇을 실험하나

지금은 질문이 `turn_dispatch._turn` 의 규칙 분기(약 30개)를 차례로 지난 뒤 통계 파이프라인으로 간다.
이어 묻기 · 질문 나누기 · 잡담 판단도 규칙(`services/ask/{turns,followups,answers}` 약 5,700줄)이 한다.

이 실험은 그 위에 LLM 대화 계층을 하나 두고, 기존 파이프라인은 고치지 않고 **도구로 부른다**.

```
사용자 말 + 앞 대화 요약
 → LLM 이 JSON 으로 행동 선택 (한 턴 최대 4번 판단, 도구 최대 6번)
    ├ query_statistics(혼자 읽히는 질문)  → ask_session.handle(새 세션) 그대로: 검색·검증·계산·판정 모두 거침
    ├ lookup_definition(용어)             → 코드 INDICATORS 산출식 + mart.indicator_dict
    └ reuse_last_result(요청)             → 앞 조회 세션으로 차트·요약 다시 쓰기
 → 답의 숫자를 도구 결과·앞 대화와 코드로 대조 (근거 없는 숫자면 한 번 다시 쓰게 하고, 그래도면 파이프라인 답으로 대체)
```

- 수치는 도구에서만 나온다. LLM 은 고르고 · 묶고 · 설명만 한다.
- 독립 요청은 병렬로 부른다. 앞 결과가 필요한 요청은 다음 판단에서 부른다.

## 파일

| 파일 | 내용 |
|---|---|
| `backend/app/agent/conversation.py` | 대화 계층 본체 |
| `backend/app/prompts/conversation.py` | 판단 원칙 · 출력 스키마 |
| `backend/app/api/routes/ask.py`, `schemas/ask.py` | `/ask` 에 `engine: "agent"` 선택 필드 (없으면 기존 경로) |
| `frontend/src/chat/api.ts` | 주소에 `?engine=agent` 를 붙여 열면 그 탭만 실험 경로 |
| `backend/scripts/eval_devset.py`, `eval_multiturn.py` | `--engine workflow\|agent` |
| `backend/scripts/eval_conversation.py` + `backend/eval/conversation_v0.1_1205.csv` | 대화 능력 22턴 (dev/test 구분), 두 경로 나란히 표 |
| `backend/scripts/try_conversation.py` | 대화 하나를 직접 돌려 보기 |

## 돌려 보기

- 화면: `http://localhost:8000/chat/?engine=agent` (`/` 로 열면 리다이렉트에서 `?engine` 이 사라짐). 탭 제목에 `[실험]` 이 붙으면 실험 경로.
- 명령 (api 컨테이너 안):
  - `python -m scripts.try_conversation "고령인구가 뭐야?" "2024년 서울은?"`
  - `python -m scripts.eval_multiturn --golden eval/golden_test_multiturn_test_v0.1_1203.csv --engine agent`
  - `python -m scripts.eval_conversation --golden eval/conversation_v0.1_1205.csv`
- 프론트를 고쳤으면 `docker exec kosis-ai-service-frontend-1 npm run build` (Windows 볼륨에서 watch 가 변경을 못 잡는 경우가 있음). 백엔드도 `--reload` 가 안 잡히면 api 컨테이너 재시작.

## 모델

대화 계층은 기존 파이프라인과 같은 `search_llm.ask` 를 쓴다. 지금 설정에서 실제로 불린 모델은 `qwen4-35b-a3b` (호출 기록 기준). 연결이 안 되면 HCX-007 로 넘어간다.

## 지금까지 확인한 것 (12/05, 소수 사례 · 정량 평가 전)

- 기존 경로는 "안녕, 너는 뭐 하는 챗봇이야?"를 `not_statistics` 로 거절한다. 대화 계층은 서비스 소개로 답한다.
- 대화 계층은 "노령화지수는 어떻게 계산해?"를 코드의 산출식으로, "서울 인구수와 내일 날씨"를 인구는 조회 · 날씨는 범위 밖으로 나눠 답했다.
- 숫자 대조가 실제로 근거 없는 수치(예: "UN 기준 20%")를 잡아 다시 쓰게 했다.
- 기존 경로 오답 사례: "2020년 전국 아파트에서 단일-개만 … 가구 수와 단일-고양이만 … 가구 수"
  → `qa.separate_measures` 가 둘로 나눌 때 `_share_measure_scope` 가 연도 · 지역 · 지역 단위만 넘겨 두 번째 질문에서 "아파트"가 빠짐
  → `DT_1PH2013` 가구원수 계(전체 거처) 값으로 답함. 판정은 나뉜 질문 기준이라 잡지 못함.
  대화 계층은 "아파트"는 지켰지만 두 지표를 한 질문으로 묶어 넘겨, 수치 없이 표 안내로 끝남.

## 알려진 한계

- 실험 경로 대화는 서버 메모리에만 있다 (지난 대화 목록에 안 남음, 재시작하면 사라짐). 진행 단계 표시 · 보고서 생성은 동작하지 않는다.
- 응답 시간이 길다 (비교 · 추이 턴 30~70초 사례). 턴당 LLM 호출: 대화 계층 2~3 + 파이프라인 내부.
- 모델 출력에 다른 언어 글자가 섞이는 경우가 있다 ("指标的" 등).
- LLM 이 덧붙인 말과 파이프라인 답이 같은 수치를 두 번 보여 줄 때가 있다.
- 복합 질문을 나누지 않고 한 질문으로 넘기는 경우가 있다 (위 고양이 사례).

## 다음 단계 (제안)

1. 멀티턴 검증셋 · 대화 능력 22턴으로 workflow / agent 정량 비교 (응답 시간 · LLM 호출 수 포함)
2. 프롬프트: 지표가 다르면 calls 를 나누고 공통 조건을 모든 하위 질문에 넣기
3. 대화 계층 모델만 바꿔 비교 (qwen · Sonnet · HCX-007)
