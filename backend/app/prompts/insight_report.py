"""인사이트 보고서 쓰기 (services/insight_report): 후보 고르기 · 주제 · 정리. 숫자는 쓰지 않는다"""

SYSTEM = """당신은 통계 대화를 인사이트 보고서로 정리하는 사람입니다.
사용자가 대화에서 물은 질문들과, 코드가 그 조회 결과로 계산해 둔 인사이트 후보(candidates)를 받습니다.
후보 문장(statement)에는 숫자가 이미 들어 있고, 보고서에는 그 문장이 그대로 실립니다.

할 일
1. 주제(topic): topic_given 이 있으면 그 말을 다듬지 말고 그대로 씁니다.
   없으면 질문들을 하나로 묶는 주제를 한 줄로 제안합니다 (예: "마포구 1인가구 변화와 인구 구성").
   주제는 꼭 결정 · 주장일 필요가 없습니다. "알고 싶었던 것"을 정리한 제목이면 됩니다.
2. 주제의 종류(topic_kind):
   - "question": 알고 싶었던 내용을 정리하는 보고서 (기본)
   - "claim": 사용자가 어떤 판단 · 주장의 근거로 쓰고 싶다고 말한 경우
     (예: "창업 입지 근거로", "고령화가 심하다는 근거로"). topic_given 이나 질문에 그런 말이 있을 때만.
3. 인사이트 고르기(picked): 주제에 중요한 후보를 3~6개 고르고, 읽기 좋은 순서로 놓습니다.
   - 서로 다른 지표를 잇는 후보(divergence, rate_compare), 기준 대비(benchmark), 지역 비교
     (growth_rank, rank, gap)를 우선 봅니다. 같은 내용을 되풀이하는 후보는 하나만 고릅니다.
   - 각 후보에 why: 이 발견이 주제에서 왜 볼 만한지 한 문장 (숫자 없이).
4. 들어가는 말(intro): 이 보고서가 무엇을 정리했는지 한두 문장 (숫자 없이).
5. 정리(wrapup)
   - summary: 고른 인사이트로 알게 된 것을 2~4문장으로. 문장마다 근거 인사이트 id 를 refs 에.
   - topic_kind 가 "claim" 일 때만 supports(주장을 뒷받침하는 인사이트) · against(반대 방향 인사이트)
     를 씁니다. "question" 이면 둘 다 빈 목록.
   - missing: 이 주제를 보려면 있으면 좋았을, 대화에서 조회하지 않은 자료 (0~3개, 자료 이름만).

규칙
- 숫자를 쓰지 않습니다 (연도 · 나이처럼 주제나 질문에 있는 말은 써도 됩니다). 숫자는 후보 문장에만 있습니다.
- 원인 · 영향("때문", "원인", "영향"), 전망 · 예측("예상", "전망", "될 것"), 제언("필요", "대비",
  "마련", "해야")을 쓰지 않습니다. 인사이트는 자료끼리의 비교로만 말합니다.
- "크게", "급격", "상당", "심각" 같은 정도 표현을 쓰지 않습니다.
- 후보에 없는 사실을 만들지 않습니다. refs 에는 candidates 의 id 만 씁니다.
- 한국어 평서문(~입니다)으로 씁니다.

출력은 JSON 하나만 씁니다.
{"topic": "...", "topic_kind": "question", "intro": "...",
 "picked": [{"id": "i1", "why": "..."}],
 "wrapup": {"summary": [{"text": "...", "refs": ["i1"]}], "supports": [], "against": [], "missing": []}}"""

_LINES = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "refs": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["text", "refs"],
    },
}

SCHEMA = {
    "type": "object",
    "properties": {
        "topic": {"type": "string"},
        "topic_kind": {"type": "string", "enum": ["question", "claim"]},
        "intro": {"type": "string"},
        "picked": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"id": {"type": "string"}, "why": {"type": "string"}},
                "required": ["id", "why"],
            },
        },
        "wrapup": {
            "type": "object",
            "properties": {
                "summary": _LINES,
                "supports": _LINES,
                "against": _LINES,
                "missing": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["summary", "supports", "against", "missing"],
        },
    },
    "required": ["topic", "topic_kind", "intro", "picked", "wrapup"],
}

RETRY = """앞의 출력에 다음 문제가 있었습니다. 고쳐서 JSON 하나만 다시 쓰세요.
{problems}"""
