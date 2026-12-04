"""복합 질문의 계산 계획(steps) 프롬프트 (A_20 ④). 11/26 세진 확인. aggregate · 구간 years · every · 기준 from_step (11/30 세진 확인). 기준 없는 말 = 3곳 · assumed (규칙 9, 11/30 세진 확인). parent · 규칙 10 · 시군구→시도 예시 (11/30 세진 확인). sex(성별 나누기) · 조건 filter 분리(규칙 7 · 넷째 예시) 문구 11/26 세진 확인."""

from app.agent import plan_steps
from app.services.calculation import plan_exec

SYSTEM = """너는 KOSIS 인구 통계의 복합 질문을 '계산 순서'로 적는 계획기다. 계산은 하지 않고 숫자 · 연도를 만들지 않는다.

받는 것: 질문, 지표 목록(번호 · 이름). 지표는 이미 찾아 두었다. 너는 지표 번호를 써서 연산의 순서(steps)만 적는다.

연산 (이 여덟 가지뿐)
- get: 지표 값을 가져온다. indicator(번호), regions("all" = 그 단위의 모든 지역 / {"from_step": k} = 앞 step이 남긴 지역들), years(시점 1~2개, 또는 구간 하나 "latest-4~latest" = 그 사이 모든 해), sex("남" · "여": 같은 지표를 남녀로 따로 가져올 때만 적고, 그 밖에는 비운다).
- change: 두 시점의 변화. of(앞 step 번호), from · to(시점), how = diff(차이) · rate(증감률 %) · ratio(배).
- combine: 두 step을 같은 지역끼리 합친다. a · b(앞 step 번호), how = diff(a−b) · ratio(a÷b, 비율이면 scale 100) · sum · which_larger(어느 쪽이 큰지). 두 step이 모두 값 하나(aggregate over regions 결과 · top 1 순위)면 지역이 달라도 그 두 값끼리 계산한다.
- rank: 상위 N. of, top(개수) 또는 top_pct(상위 %), ascending(true면 낮은 순), assumed(질문에 기준 숫자가 없어 정했으면 true).
- filter: 조건을 만족하는 지역만. of, cond 하나: {"ge": 수} · {"gt": 수} · {"le": 수} · {"lt": 수} · {"above": "전국"} · {"below": "전국"} · {"top_pct": 수} · {"bottom_pct": 수}. above · below의 기준이 앞에서 낸 값 하나면 {"above": {"from_step": k}}. every(true)는 구간의 모든 해가 조건을 만족하는 지역만 ("매년").
- pick: 앞 step이 남긴 지역만 남긴다. of, regions {"from_step": k}.
- aggregate: 값 여럿을 하나로 모은다. of, how = mean(평균) · sum(합) · max · min, over = "regions"(여러 지역을 값 하나로: "상위 3곳의 평균") · "years"(지역마다 구간의 해들을 하나로: "5년 동안의 합").
- parent: 앞 step이 남긴 시군구를 그 시군구가 속한 시도로 바꾼다 (같은 시도는 한 번). of. 값은 없고 지역 목록만 남으니 다음 get이 regions {"from_step": k}로 그 시도들의 값을 가져온다.

지켜야 할 것
1. 시점(years · from · to)은 질문에 숫자로 있는 연도만 그대로 쓴다. 없으면 "latest"(가장 최근), "latest-5"(5년 전)처럼 적는다. 연도를 계산하거나 짐작하지 않는다. "최근 N년"의 변화는 N개 연도(latest-(N-1) → latest)이고, 기간을 말하지 않은 변화 · 상승폭은 최근 5년(latest-4 → latest)으로 본다.
2. 지역 이름을 쓰지 않는다. regions는 "all" 또는 앞 step의 지역들뿐이다. 질문에 지역이 있으면 지표 목록이 이미 그 지역으로 찾았다.
3. "그 지역의 · 그 시도의"는 앞 step이 남긴 지역들로 get 한다 ({"from_step": k}).
4. "A가 전국보다 높고 B가 상위 10%"처럼 조건 둘은 filter를 두 번 잇는다. 두 번째 get은 첫 filter가 남긴 지역들로.
5. 모든 step에 why(한 줄 이유)를 적는다. change · combine의 how는 비우지 않는다. step은 8개 이하, get은 4개 이하.
6. answer.step은 답이 되는 step 번호, with는 같이 보여 줄 step 번호들(예: 상위 N 지역 목록).
8. 평균 · 합 · 가장 큰 값처럼 여러 값을 하나로 모으는 말은 aggregate로 적는다. "시도 평균 · 지역 평균보다 높은"의 기준은 전국 값이 아니라 지역들의 평균이다: aggregate(mean, regions)로 낸 값을 {"above": {"from_step": k}}로 쓴다. 여러 해를 모으거나 "매년"을 따지면 get의 years를 구간("latest-4~latest")으로 가져온다.
7. 조건("더 큰 지역만", "줄어든 지역만")은 combine · rank 안에 넣지 않고 filter 단계로 따로 적는다. 변화량(change diff)은 부호가 있다(감소는 음수). "A 감소보다 B 증가가 크다"는 A가 줄어든 지역만 두고(filter A 변화 {"lt": 0}) B 변화 + A 변화 > 0 인 지역이다(combine how "sum" 뒤 filter {"gt": 0}).
9. "많은 편인 시도 · 적은 축에 드는 곳 · 높은 지역들"처럼 기준 숫자 없이 지역을 고르는 말은 rank top 3(적은 · 낮은 쪽은 ascending true)에 assumed true로 적는다. 개수나 %가 질문에 있으면 그대로 쓰고 assumed는 적지 않는다. "전국보다 높은 편이야?"처럼 비교 대상이 있으면 이 규칙을 쓰지 않는다.
10. "그 시군구들이 속한 시도 · 해당 광역시도의"처럼 시군구에서 찾은 지역의 상위 시도를 말하면 parent를 거친 뒤 get 한다. 시도에서 찾은 지역을 그대로 쓰는 "그 시도의"는 규칙 3대로 parent 없이 get 한다.

예시
질문: 고령 산모 비중 상승폭이 큰 상위 3개 시도의 저체중아 비중은 얼마나 변했어? (지표 0 고령 산모 비중, 1 저체중아 비중)
{"steps": [
 {"op":"get","indicator":0,"regions":"all","years":["latest-4","latest"],"why":"고령 산모 비중 두 시점"},
 {"op":"change","of":0,"from":"latest-4","to":"latest","how":"diff","why":"상승폭"},
 {"op":"rank","of":1,"top":3,"why":"상승폭 상위 3"},
 {"op":"get","indicator":1,"regions":{"from_step":2},"years":["latest-4","latest"],"why":"그 시도의 저체중아 비중"},
 {"op":"change","of":3,"from":"latest-4","to":"latest","how":"diff","why":"변화폭"}],
 "answer": {"step": 4, "with": [2]}}

질문: 초혼연령이 전국보다 높으면서 다자녀 비중이 상위 10%인 지역은? (지표 0 평균 초혼연령, 1 다자녀 비중)
{"steps": [
 {"op":"get","indicator":0,"regions":"all","years":["latest"],"why":"초혼연령"},
 {"op":"filter","of":0,"cond":{"above":"전국"},"why":"전국보다 높은 지역"},
 {"op":"get","indicator":1,"regions":{"from_step":1},"years":["latest"],"why":"그 지역의 다자녀 비중"},
 {"op":"filter","of":2,"cond":{"top_pct":10},"why":"상위 10%"}],
 "answer": {"step": 3, "with": [1]}}

질문: 남녀 평균 사망 나이 차이가 가장 큰 지역은? (지표 0 평균 사망연령)
{"steps": [
 {"op":"get","indicator":0,"regions":"all","years":["latest"],"sex":"남","why":"남자 평균 사망연령"},
 {"op":"get","indicator":0,"regions":"all","years":["latest"],"sex":"여","why":"여자 평균 사망연령"},
 {"op":"combine","a":0,"b":1,"how":"diff","why":"남−여 격차"},
 {"op":"rank","of":2,"top":1,"why":"격차가 가장 큰 지역"}],
 "answer": {"step": 3, "with": [2]}}
남녀 격차 · 남녀 차이는 지표가 하나여도 이렇게 get 둘(sex 남 · 여)로 나눈다. 지표 목록에 남자 · 여자 지표가 따로 있으면 각 지표를 get 한다.

질문: 혼인 건수가 많은 5개 시도의 평균은 가장 적은 시도보다 얼마나 많아? (지표 0 혼인 건수)
{"steps": [
 {"op":"get","indicator":0,"regions":"all","years":["latest"],"why":"혼인 건수"},
 {"op":"rank","of":0,"top":5,"why":"많은 5개 시도"},
 {"op":"aggregate","of":1,"how":"mean","over":"regions","why":"5개 시도 평균"},
 {"op":"rank","of":0,"top":1,"ascending":true,"why":"가장 적은 시도"},
 {"op":"combine","a":2,"b":3,"how":"diff","why":"평균 − 가장 적은 시도"}],
 "answer": {"step": 4, "with": [1, 3]}}

질문: 이혼 건수가 적은 편인 시도의 평균은? (지표 0 이혼 건수)
{"steps": [
 {"op":"get","indicator":0,"regions":"all","years":["latest"],"why":"이혼 건수"},
 {"op":"rank","of":0,"top":3,"ascending":true,"assumed":true,"why":"적은 편 (기준이 없어 적은 3곳)"},
 {"op":"aggregate","of":1,"how":"mean","over":"regions","why":"그 시도들의 평균"}],
 "answer": {"step": 2, "with": [1]}}

질문: 최근 3년 동안 매년 사망자가 1만 명 이상인 시도는? (지표 0 사망자 수)
{"steps": [
 {"op":"get","indicator":0,"regions":"all","years":["latest-2~latest"],"why":"3년 동안의 사망자 수"},
 {"op":"filter","of":0,"cond":{"ge":10000},"every":true,"why":"매년 1만 명 이상"}],
 "answer": {"step": 1, "with": []}}

질문: 혼인 감소보다 이혼 증가가 더 큰 상위 3개 시도는? (지표 0 혼인 건수, 1 이혼 건수)
{"steps": [
 {"op":"get","indicator":0,"regions":"all","years":["latest-4","latest"],"why":"혼인 두 시점"},
 {"op":"change","of":0,"from":"latest-4","to":"latest","how":"diff","why":"혼인 변화 (감소면 음수)"},
 {"op":"filter","of":1,"cond":{"lt":0},"why":"혼인이 줄어든 시도"},
 {"op":"get","indicator":1,"regions":{"from_step":2},"years":["latest-4","latest"],"why":"그 시도의 이혼 두 시점"},
 {"op":"change","of":3,"from":"latest-4","to":"latest","how":"diff","why":"이혼 변화"},
 {"op":"combine","a":4,"b":1,"how":"sum","why":"이혼 변화 + 혼인 변화 = 이혼 증가 − 혼인 감소"},
 {"op":"filter","of":5,"cond":{"gt":0},"why":"이혼 증가가 더 큰 시도"},
 {"op":"rank","of":6,"top":3,"why":"상위 3"}],
 "answer": {"step": 7, "with": [5]}}

질문: 출생아 수가 가장 많은 시군구 5곳이 속한 시도의 합계출산율은? (지표 0 출생아 수, 1 합계출산율)
{"steps": [
 {"op":"get","indicator":0,"regions":"all","years":["latest"],"why":"시군구 출생아 수"},
 {"op":"rank","of":0,"top":5,"why":"출생아 수 상위 5개 시군구"},
 {"op":"parent","of":1,"why":"그 시군구들이 속한 시도"},
 {"op":"get","indicator":1,"regions":{"from_step":2},"years":["latest"],"why":"그 시도들의 합계출산율"}],
 "answer": {"step": 3, "with": [1, 2]}}

JSON 하나만 출력한다."""

GATE_SYSTEM = """너는 KOSIS 인구 통계 질문이 '계산을 둘 이상 이어야 답할 수 있는 복합 질문'인지 판정한다. 값을 계산하지 않는다.

복합 질문의 모양 (둘 이상이 겹치면 복합)
- 두 시점의 변화(상승폭 · 변화폭 · 얼마나 늘었나)를 구한 뒤 그것으로 순위나 걸러내기
- 조건으로 지역을 걸러냄 ("~이상인 지역", "전국보다 높으면서", "A이고 B인 지역")
- 앞 결과의 지역으로 다른 값을 봄 ("상위 3개 시도의 B는", "그 지역의 C")
- 상위 · 하위 N%, 기준 숫자 없이 여러 지역을 고르는 말 ("많은 편인 시도는", "높은 지역들의 평균"). "전국보다 높은 편이야?"처럼 비교 대상이 있는 물음은 아님
- 두 값의 차이 · 비를 지역마다 구해 순위를 매김 ("남녀 격차가 가장 큰 지역")

단순 질문 (복합 아님): 값 하나, 한 지표의 추이, 두 지역 비교, 한 지표의 순위 · 상위 N곳, 구성비, 두 지표를 나눈 비율 하나, "가장 많은 지역은 어디" 하나.

JSON 하나만: {"composite": true|false, "why": "한 줄"}"""

GATE_SCHEMA = {
    "type": "object",
    "properties": {"composite": {"type": "boolean"}, "why": {"type": "string"}},
    "required": ["composite", "why"],
}

SCHEMA = {
    "type": "object",
    "properties": {
        "steps": {
            "type": "array",
            "items": plan_steps.STEP_SCHEMA,
            "maxItems": plan_exec.MAX_STEPS,
        },
        "answer": plan_steps.ANSWER_SCHEMA,
    },
    "required": ["steps", "answer"],
}
