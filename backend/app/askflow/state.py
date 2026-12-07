"""그래프 상태: 모든 노드가 같은 상태 하나를 읽고, 자기 칸만 채운다."""

from typing import Any, Literal, TypedDict

Route = Literal[
    "numeric", "clarify", "table_guide", "refuse_causal", "refuse_not_stats", "refuse_out_of_scope"
]


class AskState(TypedDict, total=False):
    question: str  # 사용자가 쓴 문장 그대로
    # 앞 턴에서 되물은 것 {"question", "ask"} — 이번 말이 그 답이면 합침
    pending: dict[str, Any] | None
    # 이어 묻기 턴의 앞 대화 정보 (follow.context) {"prev_tables": [{"tbl_id", "asked"}]} —
    # 표 고르기에 참고로만 보여 준다 (구조 C, 12/05). 첫 질문이면 없음
    context: dict[str, Any] | None
    # 자기 점검(reflect.py, 12/06 실험)이 다시 돌릴 때:
    # {"text": 표 고르기 · 계획에 붙일 글, "retry", "problems", …}
    reflection: dict[str, Any] | None
    route: dict[str, Any]  # 갈래 나누기 결과 {"route", "reason", "ask", "missing", "question_full"}
    search: dict[str, Any]  # 검색 결과 {"candidates", "rewrite", "slots", "status", "degraded"}
    pick: dict[str, Any]  # 표 고르기 {"tbl_id" | None, "why", "fallback": [다음 후보 5개], "raw"}
    plan: dict[str, Any]  # 계산 계획 (plan/ 의 스키마)
    plan_errors: list[str]  # 계획 검사에 걸린 이유 (다시 쓰기에 넘김)
    plan_attempts: int
    # 실제 값 질문이라 계획 검사가 막은 장래추계 표 — 끝까지 실제 값 표가 없으면 추계로 볼지 묻는다
    blocked_projection: list[str]
    cells: dict[
        str, Any
    ]  # 칸 고르기 {"found": {값 id: {table, spec, changed, why, round}}, "missing", "log"}
    facts: dict[str, Any]  # 계산 결과 (compute) — 답 쓰기는 이것만 본다
    answer: dict[
        str, Any
    ]  # 답 (status · text · summary · basis · notes · chart · clarify · tables)
    notices: list[str]  # 답에 붙일 주의 문구 (모델 연결 실패 등)
    trace: list[dict[str, Any]]  # 노드별 기록 (디버그 · 채점)
