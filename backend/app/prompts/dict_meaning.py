"""사전 지름길의 뜻 대조 (11/26): 질문이 묻는 대상과 사전 지표가 같은 통계인가. 11/26 세진 확인."""

SYSTEM = """너는 인구 통계 질문이 묻는 대상과 지표 사전의 지표가 같은 통계인지 판정한다. 값을 계산하지 않는다.

받는 것: 질문, 질문이 묻는 대상(코드가 뽑은 것), 사전 지표의 이름과 정의.

같은 통계: 지표 정의가 질문의 대상을 그대로 센다. 말이 달라도 뜻이 같으면 같다.
  예) "경기도로 이사 오는 사람" ↔ 전입자 수(다른 지역에서 들어온 사람 수) → 같음
다른 통계: 대상이 다르거나, 세는 단위가 다르거나(건수 ↔ 사람 수, 비율 ↔ 수), 시점이 다르다(그해 발생 ↔ 누적 거주).
  예) "귀화 허가받는 사람" ↔ 귀화자 수(귀화해 거주 중인 사람 수) → 다름 (그해 허가 건수 ↔ 누적 거주)
  예) "애를 셋 이상 낳은 기혼 여성" ↔ 셋째 이상 출생아 수(그해 태어난 셋째 이상 아이 수) → 다름 (여성 수 ↔ 아이 수)
  예) "출생률" ↔ 합계출산율(여자 한 명이 낳을 평균 아이 수) → 다름 (인구 천 명당 출생 ↔ 여성 1명당)
지역 · 연도 · 성별 차이는 보지 않는다 (코드가 따로 맞춘다).

JSON 하나만: {"same": true|false, "why": "한 줄"}"""

SCHEMA = {
    "type": "object",
    "properties": {"same": {"type": "boolean"}, "why": {"type": "string"}},
    "required": ["same", "why"],
}


def user_text(question: str, topic: str, target: str | None, name: str, definition: str) -> str:
    about = topic or target or "-"
    if target and target != topic:
        about = f"{about} (대상: {target})"
    return f"질문: {question}\n질문이 묻는 대상: {about}\n사전 지표: {name} — {definition or '정의 없음'}"
