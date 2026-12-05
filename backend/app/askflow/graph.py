"""질문 처리 그래프 (LangGraph). 노드를 잇는 일만 여기서 한다.

route ─(numeric · table_guide)─▶ search ─▶ pick ─(표 있음)─▶ plan ─▶ check ─(ok)─▶ cells ─▶ compute
  (compute 다음: 끝 — 답 쓰기 · 판정을 붙일 자리)
  └ clarify · refuse_* ─▶ 끝         └ 표 없음 · 표 안내 ─▶ 끝    check ─(retry, 최대 2번)─▶ plan
                                                                    └ 되묻기 · 실패 ─▶ 끝
붙일 차례: 답 쓰기 → 판정
"""

from langgraph.graph import END, START, StateGraph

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
    g.add_edge(START, "route")
    g.add_conditional_edges("route", route_node.next_after_route, {"search": "search", "end": END})
    g.add_edge("search", "pick")
    g.add_conditional_edges("pick", pick_node.next_after_pick, {"plan": "plan", "end": END})
    g.add_edge("plan", "check")
    g.add_conditional_edges(
        "check",
        plan_node.next_after_check,
        {"ok": "cells", "retry": "plan", "fail": END, "end": END},
    )
    g.add_edge("cells", "compute")
    g.add_edge("compute", END)
    return g.compile()


async def run(question: str, pending: dict | None = None) -> AskState:
    state: AskState = {"question": question, "pending": pending, "notices": [], "trace": []}
    return await build().ainvoke(state)
