# 챗봇 한 턴의 흐름과 불분명한 곳 (2026-11-30)

질문 하나가 `POST /ask`로 들어와 답이 나가기까지의 경로를 코드 기준으로 정리했다.
줄 번호는 `refactor/split-qa` 브랜치(develop b724be1 + qa 분리) 기준이다.
"불분명한 곳"의 각 항목은 **[확인]**(코드로 직접 확인) / **[추정]**(코드에서 추론, 재현 테스트 필요)로 표시했다.

---

## 1. 전체 그림

```
POST /ask (api/routes/ask.py)
 └ ask_session.handle()                                       ask_session.py:4606
    ├ 세션 불러오기 · 로그인 바뀜/만료 확인
    ├ 보고서 말이면 → 보고서 에이전트(_agent_turn)로 끝
    ├ ① _turn()            : 이 말이 무엇인지 가르고 첫 답을 만든다     (2절)
    ├    NEW면 with_asked_shape (말한 차트 모양)
    ├ ② _attach_tables()   : 첫 답을 통계표 경로로 바꾸거나 채운다     (3절)
    ├ ③ refusal.finalize() : 거절 사유 문장으로 바꾼다
    ├ ④ _judged()          : LLM 판정 → 틀렸으면 다시 계산 고리        (3절)
    ├ 요약 · 그림 · 안내(notice) 붙이기
    └ next_state() → 저장
```

첫 답을 만드는 길은 두 가지다.

| 길 | 하는 일 | 쓰는 곳 |
|---|---|---|
| `_new(question, state)` | 질문 이해(LLM) → 앞 조건 이어받기(`inherit`) → `qa.ask` → 복합 판별(`_composite`) | 새 질문, 복원 문장, 되묻기 답 대부분 |
| `_answer(conditions)` | 조건만으로 `qa.answer` (질문 이해 없음) | 조건 변경(CHANGE), 지역 되묻기 답, 연령/조사 바꾸기 |

`qa` 안쪽(질문 이해 → 바로잡기 → 계산 → 답 문장)은 `backend/app/services/qa/__init__.py` 설명과 같다.
`qa.answer` 안의 **사전 게이트**는 사전 답이 질문 조건을 다 담았는지 `dict_binding`으로 견주고, 아니면 `grounded=False`로 표시해 ②에서 통계표 경로로 넘기게 한다.

---

## 2. ① `_turn`: 이 말이 무엇인가 (ask_session.py:2292–2699)

위에서 아래로 평가한다. **앞 분기가 잡으면 뒤 분기는 보지 않는다.**

| # | 조건 | 결과 | 길 |
|---|---|---|---|
| 1 | 내부 지시 요청 | 거절 | — |
| 2 | 되묻기 답(`pending=question_clarification`) | 지역/광역 수/표 칸/대안 고르기 → REPLY. 실패 시 질문에 지표·'알려' 등이 있으면 상태를 버리고 아래로 | `_new` / 저장된 답 |
| 3–5 | 광역 개수 · 이동 범위 · 모호한 지역 | 되묻기(REPLY) 또는 `_movement` | — |
| 6 | 표 고르기 답 | 고른 표로 바로 계산 또는 표 안내 (REPLY) | `dynamic_indicator.answer_choice` |
| 7 | 연도 되묻기 답 | REPLY | `_new(merged, None)` |
| 8 | 지역 되묻기 답 | REPLY | `_answer` |
| 9 | 잡담 · 이른 거절 | CHAT / 거절 | — |
| 10 | 지표 여럿을 따로 물음(`qa.separate_measures`) | 지표마다 `_new` 병렬 → 나란히 | `_new` × N |
| 11 | 이어받을 조건 없음(직전이 표 안내면 지역만 바꾼 말일 때만 이어받음) | 요약 · 그림 · 지표 되묻기 · 또는 새 질문 | `_new(q, None)` |
| 12 | 완결 질문(지표+기간+지역) | NEW | `_new(q, state)` |
| 13–14 | 총인구 연령만 바꿈 · 조사 바꿈 | CHANGE | `_answer` |
| 15 | 대화 정리 말 | 대화 요약 | LLM `split_talk` |
| 16 | 자세히 · 출처 · 표 질문 · 왜 | DETAIL / SOURCE / 표 찾기 / SUMMARY | — |
| 17 | **LLM 복원**(`follow_restate`, 기본 꺼짐) | 직전 대화로 문장 복원 → followup이면 CHANGE | `_new(restored, state)` |
| 18 | 비율 이어 묻기 | CHANGE | `_new` |
| 19 | 바뀐 조건 찾기: 코드 규칙 사슬(성비 · 연도만 · 기간 길이 · 순서 · 순위 범위 · 연령 · 구성비 · 지역) → 없으면 LLM `extract` | delta | — |
| 20 | 지표를 말하지 않았고 상대 기간/연도가 있으면 | **무조건 CHANGE로 덮어씀** | — |
| 22 | CHANGE: `apply_changes`로 조건 갱신 | CHANGE. 표 경로 답이면 지표마다 다시 찾기 | `_answer` |
| 23–24 | 그림 · 요약 | CHART / SUMMARY | — |
| 25 | 나머지 | NEW | `_new(q, state)` |

**지금 설정(`follow_restate=False`, `follow_sure_rules=False` 기본값)에서는 17번 복원 경로가 돌지 않는다.**
조건을 바꾼 후속 질문은 거의 모두 22번(`_answer`)으로 간다.
`_answer(conditions)`는 `qa.answer`를 **질문 문장 없이** 부르므로 그 안의 사전 게이트(질문이 있어야 돈다)가 돌지 않는다.

---

## 3. ② 첫 답 이후: 바꾸기 · 채우기 · 판정

### `_attach_tables` (ask_session.py:2995)
하나가 처리하면 뒤 단계는 돌지 않는다. "교체"는 `res.clear()` 후 새 답으로 바꾸는 것.

| 순서 | 조건 | 하는 일 |
|---|---|---|
| 0 | CHART · SUMMARY · DETAIL 등 | 건너뜀 |
| 1 | 지표 나누기(CROSS_DYNAMIC) | 두 표로 계산 → 교체 |
| 2 | 사전에 없는 지표 등(SEARCH_INSTEAD) | 캐시 → 표 찾기 → `dynamic_indicator.compute_from_handoff` → 나누기 감지 → 표 안내. 교체 |
| 3 | `_fill_asked` (**NEW만**) | 질문 분해가 센 대상 중 빠진 것을 표로 계산해 나란히 → 교체, 범위 밖은 ※ 안내 |
| 4 | `ungrounded` (**NEW만**, 게이트가 `grounded=False`) → `_dynamic_instead` | 표 경로 값으로 교체 (같은 값이면 사전 답 유지) |
| 5 | 표 먼저(연도/연령 대안) (NEW · REPLY) | 표에서 물은 조건으로 계산 → 교체 |
| 6 | 찾아볼 만한 실패 (NEW · REPLY · 일부 CHANGE) | 표 경로 계산 또는 표 안내 |
| 7 | 그 밖 | 표 카드만 붙임 |

### 통계표 경로 (`dynamic_indicator.py`)
`compute_from_handoff` → 대상이 여럿이면 `multi_indicator.answer`, 하나면 `_compute_target`
→ 후보 표 최대 5개(`attempt_list`)를 차례로 `_try` → `build`(표 거르기 → `choose`로 칸 고르기 → 계산 spec)
→ 칸을 못 고르면 단계적 재시도: 규칙 → binding → LLM 칸 고르기(`cell_pick`) → binding → `recell` → 첫 후보
→ 답 문장은 `qa.answer`/`qa.summary` 재사용 → 성공하면 계획 캐시에 저장.

`_compute_target`(579줄)은 준비 · 재시도 전략(안쪽 함수 8개) · 라운드 실행 · repick · 결과 고르기/대안의 다섯 덩어리로 나뉜다.

### `refusal.finalize` → `_judged`
- `finalize`: 범위 밖 지표 · 읍면동 · partial_match 등을 거절 문장으로 바꾼다 (값 · 차트는 지우지 않음).
- `_judged` (ask_session.py:4177): LLM이 답을 판정 → retry면 행동 고르기(`agent_action.choose`) → 다시 계산 → 2차 판정 ok면 교체. 포기 · 시간 초과면 `_loop_end`(되묻기 / 답변 불가 / 처음 답 + 주의 문구).

---

## 4. 불분명한 곳 (원인 · 해결 방안 다시 확인함)

표시: **[확인]** 코드 · 실행으로 확인 / **[추정]** 코드에서 추론, 재현 테스트 필요 / **[설계]** 의도된 동작으로 보임(고칠 대상 아님, 기록만).
각 항목은 고치기 전에 재현 테스트부터 쓴다.

### 고칠 것

| # | 무엇 | 원인 | 해결 방안 | 영향 |
|---|---|---|---|---|
| 1 | **[설계 · 팀 확인] 칸 후보가 8개 이하면 LLM 없이 대안 답으로 감** | 회귀 아님. 후보 수 경계(`MAX_ASK_OPTIONS`=8)는 되묻기 시절 규칙이 남은 것: 11/18 `82e1078` 때 ≤8은 사용자에게 되묻기, >8만 칸 고르기 LLM → 11/26 `dead1eb` 되묻기 제거, ≤8은 실패 이유에 ` (후보: …)`를 붙임(`_unsettled`, dynamic_indicator.py:880) → 11/29 `456b3d6` 첫 후보로 답하고 "A · B 중 A로 답했습니다" 안내, 판정이 거절하면 나머지 후보를 하나씩(`first_option`, repick). `CELL_FAILURES`(cell_pick.py:17)는 접미사 붙은 문구에 안 맞아 ≤8은 LLM을 건너뛴다 (`needs_llm` 직접 확인) | 정책 결정: 적은 후보도 첫 후보 전에 LLM이 먼저 고르게 할지. 먼저 devset에서 `first_option`으로 답한 건이 얼마나 틀리는지 센다. 바꾸기로 하면 정규식에 접미사 허용 `…칸을 고르지 못함(?: \(후보: .*\))?$` (대안 답 앞에 LLM 호출 하나 추가) | 칸 고르기 정확도 |
| 2 | **[확인] 비율 답의 분모 이름이 빠짐** | dynamic_indicator.py:1925 `whole_label or _label_name(...) if isinstance(den, str) else ""`가 `(A or B) if C else ""`로 읽힘. 모집단 연령으로 분모가 리스트면 `whole_label`이 있어도 `""` | `whole_label or (_label_name(...) if isinstance(den, str) else "")` | 표시만 (값은 맞음) |
| 3 | **[확인] 빠진 대상은 앞 2개만 채우고 나머지는 말없이 버림** | ask_session.py:4562 `need["missing"][:2]`. 3번째부터는 계산도 안내도 없음 | 2개 넘는 대상에 "함께 물은 …은 넣지 못했습니다" 안내를 붙이거나 한도를 설정값으로. 계산 비용 때문에 한도는 두는 게 맞아 보임 | 지표 3개 이상 질문 |
| 4 | **[확인] 사용자가 말한 차트 모양이 사라짐** | `handle`이 `with_asked_shape`(4797)를 `_attach_tables` · `_judged`보다 **먼저** 부른다. 두 단계가 답을 바꾸면 `charts.build` 기본 모양으로 돌아감. 또 `age_only_change`(2479) · `survey_switch`(2486) 분기는 모양을 적용하지 않음. (일반 CHANGE는 `with_asked_shape(res, question, delta["chart"])`로 적용함) | `with_asked_shape`를 `_judged` 뒤로 옮기고, 두 분기에도 적용 | 표시 |
| 5 | **[확인] 후속 질문이 `_new`로 가면 지표 묶음을 잃음** | `inherit`(ask_session.py:611)가 `indicator`만 복사하고 `indicators` · `measure_conditions`는 복사하지 않음. 실행 확인: 직전 '출생아 수 · 사망자 수' → `inherit` 뒤 `indicators=None`. 단 지역만 바꾼 말('부산은?')은 `region_only_changes`가 잡아 `_answer`(조건 유지)로 가므로, 변경 추출이 NEW라고 한 후속 질문에서만 생긴다 | `indicators`도 이어받는다. `measure_conditions`는 **그대로 복사하면 안 된다**: 지표마다 지역 · 기간이 따로 들어 있어 새로 말한 조건이 반영되지 않는다. `apply_changes`처럼 지표마다 새 조건을 덮어써야 한다 | 다지표 후속 질문 |
| 6 | **[확인] 조건을 바꾼 후속 질문은 사전 게이트를 거치지 않음** | 문서 초안의 "게이트 판정을 무시"는 틀렸다. 실제 원인: `_answer`가 `qa.answer(conditions, trace)`를 질문 없이 불러 게이트(`question`이 있어야 돎)가 **아예 돌지 않는다.** 또 `ungrounded()`(4360) · `_fill_asked`(4542)는 NEW만 본다. 지금은 복원 경로가 꺼져 있어 후자는 영향 없음 | 방안 A: `_answer`에 `inherited_question(conditions)`를 넘겨 게이트를 돌리고, `ungrounded`가 CHANGE도 받게 한다. 방안 B: 그대로 두고 판정 고리(`_judged`, CHANGE도 판정함)에 맡긴다. **A는 게이트 LLM 호출이 후속 질문마다 늘어 비용 · 지연 판단이 필요** — 먼저 devset의 후속 질문에서 오답이 실제로 나는지 확인 | 후속 질문 정확도 |
| 7 | **[확인] 사전 답 + 표 답이 섞인 묶음은 다음 턴에 지표별 조건이 없음** | `multi_indicator.py:176`은 모든 지표가 표 경로일 때만 `measure_conditions`를 남김. `_fill_missing`으로 사전 답 A에 표 답 B를 붙인 경우 다음 CHANGE는 A만 다시 계산 [추정: 판정 고리가 B 빠짐을 잡을 수 있음] | 설계 필요: 사전 지표도 `measure_conditions`에 넣고(dynamic_spec 없이), 계산 쪽(`qa.compute`의 지표별 분기, `measure_questions`)이 섞인 묶음을 처리하게. 5번과 같이 다룬다 | 다지표 후속 질문 |
| 8 | **[확인] 판정 고리가 바꾼 답은 `refusal.finalize`를 다시 거치지 않음** | `handle`에서 `finalize`(4800) → `_judged`(4801) 순서 | 판정 고리가 답을 바꾸는 곳(4351)에서 새 답에 `finalize`를 한 번 더 부른다. 순서를 바꾸면 판정이 거절 문장을 판정하게 되어 안 됨 | 드묾 [추정] |

### 문서만 고칠 것

| # | 무엇 | 확인 결과 |
|---|---|---|
| 9 | `_judged` 설명이 실제와 다름 | `_judged` docstring은 "실패하면 처음 답 그대로"지만 `_loop_end` docstring은 "시도가 모두 값을 못 내면 답변 불가"(경우 2)를 의도로 적어 둠. **동작은 의도대로, `_judged` 설명이 낡음** |

### 낮음 · 방어 코드

| # | 무엇 | 확인 결과 |
|---|---|---|
| 10 | 판정 교체 시 `res["trace"]["answer_judge"]` (4353, `_loop_end`에도 같은 줄) | **지금은 안 터진다.** 다시 계산하는 모든 경로(`_repick_compute` · `_repick_candidates` · `_replan_compute` · `_retable`)가 `again.setdefault("trace", …)`, 답변 불가 답도 `trace`를 넣음. 새 행동을 더할 때를 대비해 `setdefault`로 바꾸는 정도 |

### 설계로 보임 (기록만)

| # | 무엇 | 확인 결과 |
|---|---|---|
| 11 | 상대 연도가 있으면 CHANGE로 덮어씀 (2617–2635) | 보고서 요청은 그 전에 처리되고(2603–2610), 그림 요청은 `delta["chart"]`가 남아 모양이 유지됨. "거기 작년엔?"을 연도 변경으로 보는 것도 자연스러움 |
| 12 | 직전이 표 안내면 지역만 바꾼 말만 이어받음 (2436) | 표 안내는 값을 계산하지 않은 답이라 이어받을 조건이 불완전 → 새 질문으로 보내는 것이 의도로 보임. 팀에 확인 |
| 13 | 판정 고리가 답을 바꾸면 ※ 안내 · `reportable=False`가 사라짐 (4351) | 새 답이 원래 질문 전체로 판정을 통과한 것이므로 옛 안내가 오히려 틀릴 수 있음. 다만 "함께 물은 …은 계산하지 못했습니다"가 새 답에도 맞는 경우가 있는지는 [추정] |

### 복원 경로(`follow_restate`)를 켤 때만 생기는 것
지금은 꺼져 있다. 켜기 전에 확인할 것: 복원 경로는 CHANGE로 표시되어 `_fill_asked` · `ungrounded` · 말한 차트 모양을 모두 건너뜀 / 복원 실패 시 `extract`(try 없음)로 가 같은 LLM 장애가 두 번째엔 예외 [추정] / `verify_restate`가 상대 기간이 있으면 지표 비교를 건너뜀 [추정].

### 조용한 대체 (`except Exception` → 로그만)
의도 확인 대상. 사용자 표시 없이 경로가 바뀐다.
- dynamic_indicator.py:2761 추계 확인 실패 → 추계로 보고 통과 / :1456 표 이름 조회 실패 → 이름 기반 검사(이혼 · 고령자 · 가구) 꺼짐 / :2419 `to_parsed` 실패 → 원래 조건
- ask_session.py:3026 표 찾기 실패 → 원래 답 / :3033 계산 실패 → 답 지운 뒤 표 안내 / :4548 빠진 대상 찾기 실패 → 채우지 않음
- refusal.py:207 분류 실패 → out_of_scope 그대로

### 같은 규칙이 여러 곳에 (분리할 때 한 곳으로)
- '계'(합계 칸) 판정: dynamic_indicator.py `TOTAL_NAMES`(46) · `TOTAL_TAIL`(567) · `TERM_TOTAL`(568) · `TOTAL_SUFFIX`(76) · `PLACE_REST`(73), cell_pick.py `TOTAL_NAMES`
- 실패한 checks 계산: `answer()`(2089)와 `skip_reason`(2271)이 다르게 거름
- binding 재시도 코드 복사: `run_binding`(2511) ↔ `llm_then_binding`(2633–2656)
- 연령 바꾸기 판단 둘: `age_only_change`(495, 총인구 전용) · `age_only_changes`(1029)
- skip 문구 문자열 비교가 흐름을 정함: 1번처럼 문구가 바뀌면 흐름이 조용히 달라진다. `why == NO_CHECKS_SKIP`(2748), `skip == EXACT_SKIP`(2905) → 문구 대신 `skip_kind` 같은 값으로

### 구조
- 순환 import: `binding` · `recell` · `multi_indicator` · `band`가 `dynamic_indicator`를 import → 함수 안 import 8곳
- 밑줄 함수(`_compute_target`, `qa._val` 등)가 사실상 공개 API
- 칸 고르기 LLM 예산(contextvar)이 `compute_from_handoff`에서만 초기화 [추정]

---

## 5. 정리 순서 제안
1. **작은 버그 PR** (`fix/chat-flow-small`): 3(빠진 지표 한도 2 → 3, 넘치면 안내, `ASKED_FILL_MAX`) · 4(차트 모양을 `_judged` 뒤 한 번) · 9(문서) · 10(setdefault). 2(분모 이름)는 팀원이 따로 고친다.
2. **다지표 후속 질문 PR**: 5 · 7을 함께 설계.
3. **후속 질문 게이트(6)**: 먼저 devset 후속 질문에서 실제 오답이 나는지 확인하고 A/B 결정.
   **칸 후보 ≤8의 LLM(1)**: 같이 devset에서 `first_option` 답의 오답 비율을 세고 팀에서 정한다.
4. **`ask_session.py` 분리**: ①(`_turn` 분기) · ②(`_attach_tables`) · ④(`_judged`)가 경계. 8(finalize 순서)은 분리하면서.
5. **`dynamic_indicator.py` 분리**: `_compute_target` 다섯 덩어리, '계' 판정 한 곳으로, skip 문구 대신 값.
