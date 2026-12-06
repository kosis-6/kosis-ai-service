"""질문 처리 그래프 (LangGraph). 노드를 잇는 일만 여기서 한다.

한 방향으로만 흐른다 (세진 12/05: 판정 노드 · 되돌리기 고리는 쓰지 않음).

route ─(numeric · table_guide)─▶ search ─▶ pick ─(수치 · 표 있음)─▶ plan ─▶ check
  │                                          │      check ─(ok)─▶ cells ─▶ compute ─▶ answer
  │                                          │      check ─(retry, 최대 2번)─▶ plan
  │                                          │      check ─(되묻기 · 실패)─▶ answer
  │                                          └ 표 없음 · 표 안내 ─▶ answer
  └ 되묻기 · 거절 ─▶ answer
answer ─▶ 끝  (상태: answered · clarify · table_guide · refused · failed)
"""

from langgraph.graph import END, START, StateGraph

from app.askflow.nodes import answer as answer_node
from app.askflow.nodes import cells as cells_node
from app.askflow.nodes import compute as compute_node
from app.askflow.nodes import pick as pick_node
from app.askflow.nodes import plan as plan_node
from app.askflow.nodes import route as route_node
from app.askflow.nodes import search as search_node
from app.askflow.state import AskState


def build():
    g = StateGraph(AskState)
    g.add_node("route", route_node.route)
    g.add_node("search", search_node.search)
    g.add_node("pick", pick_node.pick)
    g.add_node("plan", plan_node.plan)
    g.add_node("check", plan_node.check)
    g.add_node("cells", cells_node.cells)
    g.add_node("compute", compute_node.compute)
    g.add_node("answer", answer_node.answer)
    g.add_edge(START, "route")
    g.add_conditional_edges(
        "route", route_node.next_after_route, {"search": "search", "end": "answer"}
    )
    g.add_edge("search", "pick")
    g.add_conditional_edges("pick", pick_node.next_after_pick, {"plan": "plan", "end": "answer"})
    g.add_edge("plan", "check")
    g.add_conditional_edges(
        "check",
        plan_node.next_after_check,
        {"ok": "cells", "retry": "plan", "fail": "answer", "end": "answer"},
    )
    g.add_edge("cells", "compute")
    g.add_edge("compute", "answer")
    g.add_edge("answer", END)
    return g.compile()


async def run(
    question: str, pending: dict | None = None, reflection: dict | None = None
) -> AskState:
    """reflection: 자기 점검(reflect.py, 12/06 실험)이 다시 돌릴 때 붙이는 문제 · 힌트"""
    state: AskState = {"question": question, "pending": pending, "notices": [], "trace": []}
    if reflection:
        state["reflection"] = reflection
    return await build().ainvoke(state)
