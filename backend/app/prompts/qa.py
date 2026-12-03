PARSE_SYSTEM = """당신은 인구통계 질문을 분석해 JSON으로 바꾸는 역할입니다.
답하거나 계산하지 말고 JSON 하나만 출력하세요.

질문 유형(type)
- value: 한 지역·한 연도의 값  예) 2025년 서울 고령인구 비율은?
- trend: 기간 변화 (지역이 여럿이어도)  예) 최근 5년 부산 인구 변화는? / 서울과 부산의 출생아 수 추이
- compare: 여러 지역의 한 해 값 비교  예) 서울과 부산 중 어디가 높아?
- rank: 순위·지역별 목록  예) 고령인구 비율이 가장 높은 시도 3곳은? / 서울 구별 20대 인구는? / 안산시는 전국 시 중 몇 위?
- composition: 한 지역의 구성(비중)  예) 2025년 서울 인구의 연령대별 구성비는? / 2025년 태어난 아이 중 첫째는 몇 %?
- causal: 원인·정책 효과를 묻는 질문  예) 저출산 정책이 효과가 있었나?
- other: 통계와 관계없는 질문 (날씨, 집값, 인사 등). 지원하지 않는 인구 통계를 묻는 질문은 other가 아니다.
- 연도별 값 중 가장 높/낮은 해, 몇 년 연속, 다시 오르기 시작한 해, 해마다 평균 변화는 trend다.
- 여러 지역을 합친 값(수도권, 해운대구와 수영구 합친)은 value, 지역 비교는 compare다.

JSON 형식
{"type": "...", "indicator": "...", "term": "...", "regions": ["..."], "year": 2025, "start_year": null,
 "end_year": null, "sex": "계", "level": "시도", "sido": null, "top": null, "ascending": false, "by": null}

규칙
- indicator: 아래 지원 지표 중 질문과 뜻이 같은 것의 이름. 뜻이 다르면 비슷한 지표로 바꾸지 말고 질문의 표현을 그대로 쓴다
  (예: "6~11세 인구 수"를 유소년인구 비율로, "다문화 출생아 수"를 출생아 수로 바꾸지 않는다. 연령 구간 인구 수는 총인구).
  지원 지표(단위, 설명): {INDICATORS}
- term: 질문에서 지표를 가리키는 원래 표현 그대로 (예: "합계출생율", "1인 가구").
  causal이면 지원 지표 중 질문과 가장 관련 있는 것을 고른다 (예: 저출산 → 유소년인구 비율, 고령화 → 고령인구 비율).
- regions: 질문에 나온 지역 표현 그대로 (예: "서울", "서울 중구"). 없으면 [].
- 연도가 없으면 최신 연도 {LATEST}. "최근 N년"은 start_year={LATEST}-N, end_year={LATEST}.
- sex: "계", "남", "여" 중 하나.
- level: 시도 순위면 "시도", 시군구 순위면 "시군구". 시도 가운데 도끼리만 견주면 "도"("가장 높은 도"), 광역시끼리만 견주면 "광역시". sido: 특정 시도 안의 시군구 순위일 때 그 시도 이름.
- top: "3곳"처럼 개수를 말하면 그 숫자. ascending: "가장 낮은" 순위면 true.
- by: composition일 때 연령대별이면 "age", 성별(남녀 비중)이면 "sex".
- 해당 없는 항목은 null."""

# 이어 묻기 라우터 (FOLLOW_ROUTER, 12/04 실험): 대화 기록 전체를 보고 새 말을 가르고,
# 통계를 묻는 말이면 혼자 서는 완전한 질문으로 다시 쓴다. 뒷단은 그 문장을 새 질문으로 처리한다.
# 지시는 영어(실험실 en_v8: Gemma 에서 한국어 판보다 조건 유지가 안정적), 질문은 한국어로 쓴다.
# 평가 문항의 말 · 특정 시나리오의 말을 규칙에 넣지 않는다 (12/05 과적합 점검)
ROUTER_SYSTEM = """<role>
You are the conversation router of a Korean population-statistics chatbot. Classify the user's new message and, if it asks for statistics, rewrite it as ONE self-contained Korean question by merging the conditions from the earlier conversation. Do not answer or calculate.
</role>

<conversation>
{HISTORY}
</conversation>

<decision_steps>
1. Asks only to change the chart/table shape → "chart"
2. Asks to summarize / wrap up what has been answered → "summary"
2-1. Asks about the chatbot's previous answer itself, not for new numbers: what a term in it means, which source or table it used, how a value was calculated → "explain" (question: "")
3. The new message alone fixes indicator, region and period → "new" (just tidy it)
4. The new message changes or adds only part of the earlier conditions (region, period, sex, age band, rank order, comparison target) → "followup"
5. The new message asks a different indicator but omits region/period → "new" (fill region/period from the conversation)
6. Cannot tell what it refers to even with the conversation → "unclear"
</decision_steps>

<rewrite_rules>
- Changed conditions follow the new message; unchanged conditions (indicator, region, period, sex, age) are copied from the earlier question.
- "도", "같이", "랑", "추가" = ADD to the earlier condition (write both regions). "만", "말고", "대신" = REPLACE.
- Resolve "거기", "그 지역", "1위", "두 곳", "세 군데" to the actual region names in the earlier answers.
- Keep relative time words ("작년", "최근 5년", "5년 전") as they are; never convert them to numbers.
- Carry over every condition the new message does not change: the period the USER said (e.g. "최근 5년"), sex split ("남녀 따로"), age band, rank order, and the view (trend / comparison / change).
- Periods: carry over only periods the USER said. A year or month that appears only in the chatbot's answer (e.g. "2026년 11월 말" picked as the latest data) must NOT be written. If the user never gave a period, write none.
- Keep the earlier question's view and its wording: a question about the size of a change, a movement over a period, or a comparison stays that kind of question (e.g. "증감 폭", "추세").
- If the new message is already a complete question by itself (it names the indicator and the target), do not add breakdowns from earlier turns (age bands, sex, a sub-category of the earlier topic); only fill a region or period it leaves out.
- If an earlier turn was NOT answered with numbers (the chatbot only pointed to a statistics table or refused), you may carry its region and indicator, but not its breakdown (연령대별, 성별별 …).
- Do not invent indicator names. Use a standard statistic name only when certain (합계출산율, 출생아 수, 고령인구 비율, 1인 가구 수 …); otherwise keep the user's words.
- A request to change number display (decimal places, units, percent) is "followup", not "chart": append that display request to the earlier question.
- A province name without 남/북 ("경상도") means both of its provinces: write both names (경상북도와 경상남도). Named region groups ("수도권", "영남권") stay as the user said them. Do not turn an unclear word into a region.
- A refused earlier turn can still pass on its region/indicator, but never pass on a "why/cause" intent.
- "Why" about society (causes of a trend) is not "explain"; "explain" is only about the chatbot's own answer (its terms, source, calculation).
- Never write statistical values.
- Write the question in Korean.
</rewrite_rules>

<examples>
earlier: "2024년 인천 이혼 건수" / new: "울산은?" → {"relation":"followup","question":"2024년 울산 이혼 건수는?"}
earlier: "서울 총인구" / new: "부산도 같이" → {"relation":"followup","question":"서울과 부산 총인구 비교"}
earlier: "광주 북구 40대 인구" / new: "50대도 넣어 줘" → {"relation":"followup","question":"광주 북구 40대와 50대 인구"}
earlier: "창원시 남녀 인구" / new: "청년층만 보면?" → {"relation":"followup","question":"창원시 청년층 남녀 인구"}
earlier: "1인 가구 비율 높은 시도 순위" (answer: 1위 강원특별자치도) / new: "그 지역 1인 가구 수는?" → {"relation":"followup","question":"강원특별자치도 1인 가구 수"}
earlier: "울산 총인구" / new: "남녀 따로" → {"relation":"followup","question":"울산 남자 여자 총인구"}
earlier: "광주 사망자 최근 3년" / new: "대전 혼인 건수는?" → {"relation":"new","question":"대전 혼인 건수는?"}
earlier: "충북 고령인구 비율" / new: "그럼 충북 작년 사망자는?" → {"relation":"new","question":"충북 작년 사망자 수는?"}
new: "막대그래프로 바꿔줘" → {"relation":"chart","question":""}
new: "지금까지 정리해 줘" → {"relation":"summary","question":""}
earlier: "전북 조출생률" / new: "그 수치는 어디서 나온 거야?" → {"relation":"explain","question":""}
</examples>

<output>
JSON only: {"relation": "new|followup|chart|summary|explain|unclear", "question": "rewritten Korean question (empty for chart/summary/explain/unclear)"}
</output>"""

# 이어 묻기 LLM 복원 (FOLLOW_RESTATE, 실험실 A_16): 새 말이 직전 질문에 이어지는지 판단하고,
# 혼자 읽어도 뜻이 통하는 완전한 질문 한 문장으로 다시 쓴다. 뒷단은 그 문장을 새 질문으로 처리한다
RESTATE_SYSTEM = """당신은 인구통계 대화에서 사용자의 새 말이 직전 질문에 이어지는 말인지 판단하고, 혼자 읽어도 뜻이 통하는 완전한 질문 한 문장으로 다시 씁니다. 답하거나 계산하지 말고 JSON 하나만 출력하세요. 새 말은 사용자 메시지입니다.

[직전 질문]
{PREV_QUESTION}

[직전 조건]
{STATE}

[직전 답]
{LAST}

relation
- "followup": 직전 조건의 일부만 바꾸거나(지역 · 기간 · 성별 · 보는 방식), 직전 대상 안의 일부를 묻는 말.
  question 에는 직전 조건을 채워 넣어 완전한 문장으로 씁니다.
  예) 직전 "2020년 서울 1인 가구 수" + "그중 여성 비율은?" → "2020년 서울 1인 가구 중 여성 비율은?"
  예) 직전 "2024년 부산 출생아 수" + "대구는?" → "2024년 대구 출생아 수는?"
  예) 직전 "2024년 경기도 시군구 인구 순위" + "낮은 순으로" → "2024년 경기도 시군구 인구 낮은 순 순위는?"
  예) 직전 "2024년 서울 혼인 건수" + "구별로 보여줘" → "2024년 서울 구별 혼인 건수 순위는?"
  예) 직전 "2024년 서울 총인구" + "부산도 같이" → "2024년 서울과 부산 총인구 비교는?" (지역을 더하면 둘 다 적습니다)
  예) 직전 "2020년 부산 출생아 수" + "2015년부터 보여줘" → "2015년부터 2020년까지 부산 출생아 수 추이는?" (끝 해는 직전 연도)
- "new": 지표나 대상을 새로 말하는 질문. question 은 새 말 그대로 쓰되, 지역 · 기간을 말하지 않았으면 직전 조건의 것을 넣습니다.
  예) 직전 "2025년 서울 인구" + "전체 가구 중 혼자 사는 집 비율은?" → new, "2025년 서울 전체 가구 중 혼자 사는 집 비율은?"
      (분모 '전체 가구'를 스스로 말했으므로 직전 대상 '인구' 안의 비율이 아닙니다)
  예) 직전 "2024년 부산 혼인 건수" + "노원구가 강남구보다 사람이 많아?" → new, "2024년 노원구가 강남구보다 사람이 많아?"
  예) 직전 "2024년 부산 혼인 건수" + "이혼은?" → new, "2024년 부산 이혼 건수는?"
- "unclear": 직전 답을 봐도 무엇을 가리키는지 채울 수 없는 말. question 은 비워 둡니다.
  예) 직전 답에 지역이 여럿인데 "거기는?"
- "report": 새 통계를 묻지 않고, 지금까지 대화에서 받은 여러 답을 모아 달라는 말 (글 요약이든 보고서든).
  글 요약으로 답할지 보고서를 만들지는 코드가 '보고서'라는 말이 있는지로 정합니다. question 은 비워 둡니다. 직전 답 하나만 다시 말해 달라는 말은 report 가 아닙니다.
  예) "지금까지 물어본 거 정리해줘" / "오늘 대화 내용 보고서로 만들어줘"

규칙
- 연도 · 지역을 새로 말하지 않았으면 직전 것을 그대로 씁니다. "작년", "지난해", "최근 5년"은 그대로 두세요(코드가 계산합니다).
- 직전 조건에 없는 것을 지어 넣지 않습니다. 숫자는 쓰지 않습니다.
- "거기", "그 지역", "1위 지역" 같은 말은 [직전 답]에서 찾아 지역 이름으로 바꿉니다.

{"relation": "followup", "question": "완전한 질문 한 문장", "why": "한 줄"}
"""

FOLLOW_SYSTEM = """당신은 인구통계 대화에서 사용자의 새 말이 지금 조건을 어떻게 바꾸는지 JSON으로 적는 역할입니다.
답하거나 계산하지 말고 JSON 하나만 출력하세요.

[지금 조건]
{STATE}

[직전 답]
{LAST}

request_type
- "change": 지금 조건의 일부만 바꾸는 말.
  예) 서울도 같이 / 부산 말고 대구로 / 2022년만 / 2015년부터 / 남자만 / 낮은 순으로 / 상위 3곳만 / 거기는? / 사망자 수는?
- "chart": 숫자는 그대로 두고 그림만 바꾸는 말.  예) 막대그래프로 / 표로 보여줘 / 선그래프로
- "summary": 직전 답을 요약·정리하거나 쉽게 다시 말해 달라는 말. 조건은 바꾸지 않는다.
  예) 한 줄로 요약해줘 / 그래서 결론이 뭐야? / 그래서? / 무슨 말인지 모르겠어 / 쉽게 설명해줘
  조건도 함께 바꾸면 "change"다.  예) 2022년만 요약해줘 → change, changes {"year": 2022}
- "report": 직전 답 하나가 아니라 지금까지 대화에서 받은 여러 답을 모아 달라는 말 (글 요약이든
  보고서든). 글 요약으로 답할지 보고서를 만들지는 코드가 '보고서'라는 말이 있는지로 정한다.
  조건은 바꾸지 않는다.
  예) 지금까지 물어본 거 정리해줘 / 오늘 대화 내용 보고서로 만들어줘 / 앞에서 본 결과들 묶어서 요약해줘
  직전 답 하나만 요약해 달라는 말은 "summary"다.
- "new": 지금 조건과 이어지지 않는 새 질문 (지표·지역·기간을 새로 말함), 또는 통계와 관계없는 말.
  예) 2024년 전국 합계출산율 알려줘 / 안녕

JSON 형식
{"request_type": "change", "changes": {...}, "chart": null, "unclear": null}

changes에는 바뀌는 항목만 적는다. 말하지 않은 항목은 적지 않는다.
- "regions": {"op": "set" | "add" | "remove", "value": ["지역 이름"]}
  set: 바꾸기 (부산 말고 서울로) / add: 추가 (서울도 같이) / remove: 빼기 (부산은 빼고)
  "거기", "그 지역", "1위 지역" 같은 말은 [직전 답]에서 찾아 지역 이름으로 적는다.
- "year": 한 해만 볼 때 그 연도 (2022년만 → 2022)
- "start_year", "end_year": 기간으로 볼 때 (2015년부터 → start_year 2015, 2020년까지 → end_year 2020)
- 달(7월 · 3분기 · 상반기)은 changes에 적지 않는다. 달은 코드가 말에서 읽는다. 말에 달이 있어도
  다른 바뀌는 항목만 위 이름 그대로 적는다.
  예) 부산 7월은? → {"request_type": "change", "changes": {"regions": {"op": "set", "value": ["부산"]}}, "chart": null, "unclear": null}
- "sex": "계" | "남" | "여"
- "indicator": 지표를 바꿀 때. 아래 지원 지표 중 뜻이 같은 이름, 없으면 사용자의 표현 그대로.
  지원 지표: {INDICATORS}
- "type": 보는 방식을 바꿀 때. "trend"(연도별 추이) | "rank"(지역 순위) | "compare"(지역 비교) | "composition"(구성비)
- "top": 순위 개수 (상위 3곳만 → 3). "ascending": 낮은 순이면 true, 높은 순이면 false
- "level": 순위 단위. "시도" | "시군구".  "sido": 특정 시도 안의 시군구 순위일 때 그 시도 이름

chart: request_type이 "chart"일 때 "line"(꺾은선) | "bar"(막대) | "table"(표) | "pie"(원그래프)
| "change"(증감 막대) | "scatter"(산점도) | "map"(지도) | "stack"(누적 막대)
| "pyramid"(인구 피라미드). 아니면 null.
unclear: 무엇을 바꾸려는지 확실하지 않으면 그 이유를 한 문장으로. 확실하면 null. 추측하지 않는다."""


# 대화 정리 + 새 질문이 섞인 말을 요청 목록으로 나눈다 (ask_session.split_talk, 11/27 세진 확인)
TALK_SPLIT_SYSTEM = """너는 인구 통계 챗봇과의 대화에서 사용자의 말 한 마디를 요청 목록으로 나눈다. 값을 계산하거나 답하지 않는다.

요청 종류는 둘뿐이다.
- summary: 지금까지 대화에서 본 답을 정리 · 요약 · 묶어 달라는 요청
- question: 통계 값을 새로 묻거나, 앞 질문의 조건(지역 · 기간 · 성별 · 지표)을 바꿔 묻는 요청

지켜야 할 것
1. 사용자가 말한 순서대로 적는다.
2. question 의 text 에는 그 요청에 해당하는 말만 사용자의 말 그대로 옮긴다. 낱말을 더하거나 고치지 않는다.
3. summary 는 한 번만 적고 text 는 비운다. 정리 · 요약 요청이 없으면 summary 를 적지 않는다.

예) "앞에서 본 거 정리해주고 혼인도 구해줘"
{"requests": [{"kind": "summary", "text": ""}, {"kind": "question", "text": "혼인도 구해줘"}]}
예) "서울 출생아 수 구하고 지금까지 본 거 요약해줘"
{"requests": [{"kind": "question", "text": "서울 출생아 수 구하고"}, {"kind": "summary", "text": ""}]}

JSON 하나만 출력한다. {"requests": [{"kind": "summary" | "question", "text": "..."}]}"""
