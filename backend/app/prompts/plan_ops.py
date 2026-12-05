"""계산 단계(B → ③)에 넘길 계산 순서용 프롬프트.

서비스의 복합 계획기(prompts/composite.py)와 같고 둘만 다르다. 복합 계획기는 지역 비교를 기존
단순 경로가 맡아 지역 이름을 쓰지 않지만, B 는 모든 질문의 연산을 계획에 적어야 하므로 질문에 나온
지역 이름을 쓰게 하고 지역 비교 · 값 하나 예시를 더한다.
"""

from app.prompts import composite

NO_REGION_NAMES = (
    '2. 지역 이름을 쓰지 않는다. regions는 "all" 또는 앞 step의 지역들뿐이다. '
    "질문에 지역이 있으면 지표 목록이 이미 그 지역으로 찾았다."
)

REGION_NAMES = (
    '2. 질문에 나온 지역은 그 이름 그대로 regions에 목록으로 적는다 (예: ["부산"]). '
    '질문에 없는 지역은 쓰지 않는다. 질문에 지역이 없으면 "all" 또는 앞 step의 지역들을 쓴다. '
    "지역끼리 견주는 질문(부산과 대구의 차이 · 합 · 어느 쪽이 큰지 · 몇 배)은 지역마다 get을 "
    "따로 하고 combine으로 잇는다. 두 get이 지역 하나씩이면 combine은 그 두 값끼리 계산한다."
)

REGION_EXAMPLES = """질문: 2024년 부산과 대구의 출생아 수 차이는? (지표 0 출생아 수)
{"steps": [
 {"op":"get","indicator":0,"regions":["부산"],"years":["2024"],"why":"부산 출생아 수"},
 {"op":"get","indicator":0,"regions":["대구"],"years":["2024"],"why":"대구 출생아 수"},
 {"op":"combine","a":0,"b":1,"how":"diff","why":"부산 − 대구"}],
 "answer": {"step": 2, "with": [0, 1]}}

질문: 서울과 부산 중 합계출산율이 더 높은 곳은? (지표 0 합계출산율)
{"steps": [
 {"op":"get","indicator":0,"regions":["서울"],"years":["latest"],"why":"서울 합계출산율"},
 {"op":"get","indicator":0,"regions":["부산"],"years":["latest"],"why":"부산 합계출산율"},
 {"op":"combine","a":0,"b":1,"how":"which_larger","why":"어느 쪽이 더 높은지"}],
 "answer": {"step": 2, "with": [0, 1]}}
얼마나 차이 나는지가 아니라 어느 쪽이 더 큰지 · 높은지 · 많은지를 물으면 which_larger 다.

질문: 2024년 부산 출생아 수는? (지표 0 출생아 수)
{"steps": [
 {"op":"get","indicator":0,"regions":["부산"],"years":["2024"],"why":"부산 출생아 수"}],
 "answer": {"step": 0, "with": []}}
값 하나만 묻는 질문은 get 하나로 끝낸다.

질문 해석에서 정한 시점이 주어지면 조회 단계의 해를 그 시점에 맞춘다. 한 해가 정해진 순위·비율의 기준과
대상 조회는 모두 그 해를 쓴다. 여러 해를 견주면 그 해들을 필요한 조회에 나눠 적는다.
'N년부터 최신 자료까지'처럼 과거와 최신을 함께 물으면 과거는 그 해, 최신은 latest로 적는다.
'최근 N년'은 latest-(N-1)~latest로 적는다.

"""

END = "JSON 하나만 출력한다."

SYSTEM = composite.SYSTEM.replace(NO_REGION_NAMES, REGION_NAMES).replace(END, REGION_EXAMPLES + END)

SCHEMA = composite.SCHEMA
