from __future__ import annotations

import asyncio
from typing import Any

from langgraph.graph import END, START, StateGraph

from app.askflow import respond, tables
from app.askflow.calculation_evidence import collect
from app.askflow.exec import ops_infer
from app.askflow.nodes import answer as answer_node
from app.askflow.nodes import cells as cells_node
from app.askflow.nodes import compute as compute_node
from app.askflow.nodes import pick as pick_node
from app.askflow.nodes import plan as plan_node
from app.askflow.nodes import search as search_node
from app.askflow.state import AskState

MAX_CELLS_SHOWN = 120
MAX_CELLS_ONE_PERIOD = 120


def cell_limit(cells: list[dict[str, Any]]) -> int:
    """결과마다 대화 계층에 넘길 칸 수 (시점이 하나일 때 · 여럿일 때)."""
    return MAX_CELLS_ONE_PERIOD if len({c.get("period") for c in cells}) <= 1 else MAX_CELLS_SHOWN


def _period_key(c: dict[str, Any]) -> str:
    return str(c.get("period") if c.get("period") is not None else "")


def split_cells(cells: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """한도 안에서 넘길 칸과 넘기지 않을 칸으로 나눈다.

    여러 시점이 넘치면 앞에서부터 자르지 않고 처음 시점 + 최근 시점부터 거꾸로 채운다. '다시 오를까'
    · '줄었어?'처럼 최근 · 미래 값이 핵심인 질문에서 그 값이 빠지지 않게 하려는 것이다. 넘기는 칸은
    원래 순서를 지킨다.
    """
    limit = cell_limit(cells)
    if len(cells) <= limit:
        return cells, []
    periods = sorted({_period_key(c) for c in cells})
    if len(periods) <= 1:
        return cells[:limit], cells[limit:]
    count: dict[str, int] = {}
    for c in cells:
        count[_period_key(c)] = count.get(_period_key(c), 0) + 1
    keep: set[str] = set()
    used = 0
    if count[periods[0]] < limit:
        keep.add(periods[0])
        used = count[periods[0]]
    for p in reversed(periods[1:]):
        if used + count[p] > limit:
            break
        keep.add(p)
        used += count[p]
    if not keep:
        return cells[:limit], cells[limit:]
    kept = [c for c in cells if _period_key(c) in keep]
    return kept, [c for c in cells if _period_key(c) not in keep]


def _after_pick(state: AskState) -> str:
    if state["route"]["route"] == "table_guide" or not state["pick"].get("tbl_id"):
        return "end"
    return "plan"


def _build(tables_only: bool = False):
    g = StateGraph(AskState)
    g.add_node("search", search_node.search)
    g.add_node("pick", pick_node.pick)
    g.add_edge(START, "search")
    g.add_edge("search", "pick")
    if tables_only:
        g.add_edge("pick", END)
        return g.compile()
    g.add_node("plan", plan_node.plan)
    g.add_node("check", plan_node.check)
    g.add_node("cells", cells_node.cells)
    g.add_node("compute", compute_node.compute)
    g.add_conditional_edges("pick", _after_pick, {"plan": "plan", "end": END})
    g.add_edge("plan", "check")
    g.add_conditional_edges(
        "check",
        plan_node.next_after_check,
        {"ok": "cells", "retry": "plan", "fail": END, "end": END},
    )
    g.add_edge("cells", "compute")
    g.add_edge("compute", END)
    return g.compile()


_GRAPH = None
_TABLES_GRAPH = None


def _start(question: str, route: str, context: dict | None = None) -> AskState:
    return {
        "question": question,
        "pending": None,
        "route": {"route": route, "question_full": question, "reason": "대화 계층", "ask": ""},
        "context": context,
        "notices": [],
        "trace": [],
    }


async def lookup(question: str, context: dict | None = None) -> AskState:
    global _GRAPH
    _GRAPH = _GRAPH or _build()
    return await _GRAPH.ainvoke(_start(question, "numeric", context))


async def find_tables(question: str) -> AskState:
    global _TABLES_GRAPH
    _TABLES_GRAPH = _TABLES_GRAPH or _build(tables_only=True)
    return await _TABLES_GRAPH.ainvoke(_start(question, "table_guide"))


def status_of(state: AskState) -> str:
    """answered · no_table · needs(부족한 조건) · failed — 코드가 정한다."""
    pick = state.get("pick") or {}
    if "pick" in state and not pick.get("tbl_id"):
        return "no_table"
    plan = state.get("plan") or {}
    if plan and state.get("plan_errors"):
        return "failed"
    if plan.get("status") == "clarify":
        return "needs"
    return "answered" if answer_node.status_of(state) == "answered" else "failed"


def _where(c: dict[str, Any]) -> str:
    return " ".join(str(x) for x in (c.get("region"), c.get("period"), c.get("label")) if x)


def _cut(shown: dict[str, Any]) -> str | None:
    """칸이 한도를 넘으면 넘기지 않은 칸을 밝히는 글을 만든다.

    '자료에 없다'가 아니라 '한 번에 N개까지만 가져올 수 있다'로 쓴다. 값은 넣지 않고 범위만 적는다.
    """
    cells = shown.get("cells") or []
    limit = cell_limit(cells)
    kept, rest = split_cells(cells)
    if not rest:
        return None
    if kept and kept == cells[: len(kept)]:
        how = f"앞 {len(kept)}개만 넘김"
    else:
        how = f"처음 시점과 최근 시점의 {len(kept)}개를 넘김"
    return (
        f"결과 칸이 {len(cells)}개인데 한 번에 {limit}개까지만 가져올 수 있어 {how}. "
        f"넘기지 않은 {len(rest)}개: {_where(rest[0])} ~ {_where(rest[-1])}"
    )


def _cells(shown: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for c in split_cells(shown.get("cells") or [])[0]:
        out.append(
            {
                "where": _where(c),
                "text": c.get("text"),
                "value": c.get("value"),
                "period": c.get("period"),
                "region": c.get("region"),
                "label": c.get("label"),
            }
        )
    return out


def _method(meta: dict[str, Any]) -> dict[str, Any]:
    """검정 · 예측 결과의 설명 (askflow 답 쓰기의 [통계 기법]과 같은 내용)."""
    out = {"kind": "forecast" if meta["test"] == "forecast" else "test", "title": meta.get("title")}
    if meta.get("h0"):
        out["h0"] = meta["h0"]
        if h1 := ops_infer.H1.get(meta["test"]):
            out["h1"] = h1
        out["alpha"] = meta.get("alpha")
    for key in ("how", "notes", "caveats"):
        if meta.get(key):
            out[key] = meta[key]
    return out


def result(state: AskState) -> dict[str, Any]:
    """대화 계층에 줄 B. 숫자는 facts(계산 노드가 만든 것)에서만 온다."""
    status = status_of(state)
    plan = state.get("plan") or {}
    facts = state.get("facts") or {}
    out: dict[str, Any] = {"status": status}
    if status == "no_table":
        out["why"] = "이 서비스가 가진 통계표에서 맞는 표를 찾지 못함"
        return out
    if status == "needs":
        clar = plan.get("clarify") or {}
        out["needs"] = {
            "kind": clar.get("kind"),
            "ask": clar.get("ask"),
            "options": clar.get("options"),
            "proposal": clar.get("proposal"),
        }
        return out
    out["restated"] = plan.get("restated")
    out["results"] = [
        {
            "from": s["from"],
            "label": s.get("label") or s["from"],
            "unit": s.get("unit"),
            "cells": _cells(s),
            "more": len(split_cells(s.get("cells") or [])[1]),
            **({"cut": cut} if (cut := _cut(s)) else {}),
            **({"missing": s["missing"]} if s.get("missing") else {}),
            **(
                {"compared": answer_node._span_text(cmp).strip(" ()")}  # noqa: SLF001
                if (cmp := (s.get("meta") or {}).get("compare"))
                else {}
            ),
            **({"method": _method(m)} if (m := s.get("meta") or {}).get("test") else {}),
        }
        for s in facts.get("shown") or []
    ]
    for key in ("changed", "missing"):
        if facts.get(key):
            out[key] = facts[key]
    if plan.get("assumptions"):
        out["assumptions"] = [
            f"{a.get('what')}: {a.get('chosen')}"
            for a in plan["assumptions"]
            if isinstance(a, dict)
        ]
    if plan.get("metrics"):
        out["metrics"] = [
            f"{m.get('name')} = {m.get('formula')}" for m in plan["metrics"] if isinstance(m, dict)
        ]
    steps = answer_node._steps(plan, facts)  # noqa: SLF001
    if steps:
        out["steps"] = steps
    if calculation := collect(state):
        out["calculation"] = calculation
    out["source_cards"] = respond._sources(state)  # noqa: SLF001
    out["sources"] = [s["name"] for s in out["source_cards"]]
    if status == "failed" and state.get("plan_errors"):
        out["why"] = state["plan_errors"][:3]
    return out


async def table_list(state: AskState) -> list[dict[str, Any]]:
    """표 안내: 고른 표 + 다음 후보 (이름 · 기관)."""
    pick = state.get("pick") or {}
    ids = [t for t in [pick.get("tbl_id"), *(pick.get("fallback") or [])] if t][:4]
    metas = await asyncio.gather(*(asyncio.to_thread(tables.meta, t) for t in ids))
    return [
        {
            "tbl_id": t,
            "name": (m or {}).get("name"),
            "org": (m or {}).get("org"),
            "picked": t == pick.get("tbl_id"),
        }
        for t, m in zip(ids, metas, strict=True)
    ]
