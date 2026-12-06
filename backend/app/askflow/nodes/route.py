"""갈래 나누기 노드: 질문을 수치 / 되묻기 / 표 안내 / 거절 중 하나로 가른다.

앞 턴에서 되물었다면(state.pending) 이번 말을 그 답으로 보고 원래 질문과 합친다.
실험실 시험(12/04): 갈래 631/633, 되묻기 이어 받기 38/38 (route_test.py).
"""

from typing import Any

from app.askflow import prompts
from app.askflow.llm import chat_json
from app.askflow.plan.ops import STATS
from app.askflow.state import AskState

ROUTES = [
    "numeric",
    "clarify",
    "table_guide",
    "refuse_causal",
    "refuse_not_stats",
    "refuse_out_of_scope",
]
SCHEMA = {
    "type": "object",
    "properties": {
        "route": {"type": "string", "enum": ROUTES},
        "reason": {"type": "string"},
        "ask": {"type": "string"},
        "missing": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["route", "reason", "ask", "missing"],
}
FOLLOW_SCHEMA = {
    "type": "object",
    "properties": {
        "route": {"type": "string", "enum": ROUTES},
        "question_full": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["route", "question_full", "reason"],
}


async def route(state: AskState) -> dict[str, Any]:
    question = state["question"]
    pending = state.get("pending")
    if pending:
        user = (
            f"원래 질문: {pending['question']}\n되물은 말: {pending.get('ask', '')}\n"
            f"사용자 답: {question}"
        )
        res = await chat_json(prompts.load("route_follow"), user, FOLLOW_SCHEMA)
        out = {**res.data, "ask": "", "missing": [], "merged_from": pending["question"]}
    else:
        system = prompts.load("route")
        if STATS:  # 통계 검정 · 예측 (12/06 실험): 검정 · 예측 질문을 수치 갈래로
            system += "\n" + prompts.load("route_stats")
        res = await chat_json(system, question, SCHEMA)
        out = {**res.data, "question_full": question}
    return {
        "route": out,
        "notices": [*state.get("notices", []), *res.notices],
        "trace": [*state.get("trace", []), {"node": "route", "model": res.model, "out": out}],
    }


def next_after_route(state: AskState) -> str:
    """그래프 갈림: 수치 · 표 안내는 검색으로, 나머지는 끝 (답 쓰기 노드가 생기면 그쪽으로)"""
    r = state["route"]["route"]
    return "search" if r in ("numeric", "table_guide") else "end"
