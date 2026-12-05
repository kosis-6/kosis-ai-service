"""그래프 상태: 모든 노드가 같은 상태 하나를 읽고, 자기 칸만 채운다."""

from typing import Any, Literal, TypedDict

Route = Literal[
    "numeric", "clarify", "table_guide", "refuse_causal", "refuse_not_stats", "refuse_out_of_scope"
]


class AskState(TypedDict, total=False):
    question: str  # 사용자가 쓴 문장 그대로
    # 앞 턴에서 되물은 것 {"question", "ask"} — 이번 말이 그 답이면 합침
    pending: dict[str, Any] | None
    route: dict[str, Any]  # 갈래 나누기 결과 {"route", "reason", "ask", "missing", "question_full"}
    search: dict[str, Any]  # 검색 결과 {"candidates", "rewrite", "slots", "status", "degraded"}
    pick: dict[str, Any]  # 표 고르기 {"tbl_id" | None, "why", "fallback": [다음 후보 5개], "raw"}
    plan: dict[str, Any]  # 계산 계획 (plan/ 의 스키마)
    plan_errors: list[str]  # 계획 검사에 걸린 이유 (다시 쓰기에 넘김)
    plan_attempts: int
    cells: dict[
        str, Any
    ]  # 칸 고르기 {"found": {값 id: {table, spec, changed, why, round}}, "missing", "log"}
    facts: dict[str, Any]  # 계산 결과 (compute) — 답 쓰기 · 판정은 이것만 본다
    notices: list[str]  # 답에 붙일 주의 문구 (모델 연결 실패 등)
    trace: list[dict[str, Any]]  # 노드별 기록 (디버그 · 채점)
