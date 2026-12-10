import asyncio
import time

from app.askflow import llm
from app.askflow.nodes import cells
from app.askflow.nodes import pick as pick_node
from app.askflow.nodes import plan as plan_node
from app.askflow.nodes import search as search_node

WAIT = 0.3


def _state() -> dict:
    return {
        "route": {"question_full": "a 와 b"},
        "plan": {"values": [{"id": "a", "measure": "XAAX"}, {"id": "b", "measure": "XBBX"}]},
        "pick": {"tbl_id": "T0", "fallback": []},
        "trace": [],
        "notices": [],
    }


def test_research_runs_values_together_and_keeps_order(monkeypatch):
    async def rewrite(system, user, schema, **kw):
        return llm.LLMResult({"query": user}, "fake", [])

    async def search(sub):
        await asyncio.sleep(WAIT)
        return {"search": {"candidates": [{"tbl_id": "T1"}]}}

    async def pick(sub):
        return {"pick": {"tbl_id": "T1" if "XAAX" in sub["route"]["question_full"] else "T2"}}

    async def ask_table(question, t, values, calc, budget=None):
        if t == "T0":
            return {}, []
        vid = values[0]["id"]
        return {vid: {"table": t, "spec": None, "tentative": None, "changed": None}}, []

    monkeypatch.setattr(cells, "chat_json", rewrite)
    monkeypatch.setattr(cells, "ask_table", ask_table)
    monkeypatch.setattr(search_node, "search", search)
    monkeypatch.setattr(pick_node, "pick", pick)
    monkeypatch.setattr(plan_node, "wants_projection", lambda q, d: False)
    monkeypatch.setattr(plan_node, "is_projection_table", lambda t: False)
    monkeypatch.setattr(cells, "same_table_pairs", lambda *a: [])

    t0 = time.perf_counter()
    out = asyncio.run(cells.cells(_state()))
    took = time.perf_counter() - t0
    assert took < WAIT * 1.8
    c_rounds = [e for e in out["cells"]["log"] if e["round"] == "c"]
    assert [e["value"] for e in c_rounds] == ["a", "b"]
    assert (
        out["cells"]["found"]["a"]["table"] == "T1" and out["cells"]["found"]["b"]["table"] == "T2"
    )
    assert out["cells"]["missing"] == []


def test_only_chosen_tables_may_be_fetched(monkeypatch):
    """KOSIS 받기는 고른 표(a)와 값마다 다시 고른 표(c)에서만 하고 후보 표(b)에서는 하지 않는다.

    받을 수 있는 수(budget)는 한 질문에서 하나를 함께 쓴다.
    """

    async def rewrite(system, user, schema, **kw):
        return llm.LLMResult({"query": user}, "fake", [])

    async def search(sub):
        return {"search": {"candidates": [{"tbl_id": "T9"}]}}

    async def pick(sub):
        return {"pick": {"tbl_id": "T9"}}

    seen: dict[str, list] = {}

    async def ask_table(question, t, values, calc, budget=None):
        seen.setdefault(t, []).append(budget)
        return {}, []

    monkeypatch.setattr(cells, "chat_json", rewrite)
    monkeypatch.setattr(cells, "ask_table", ask_table)
    monkeypatch.setattr(search_node, "search", search)
    monkeypatch.setattr(pick_node, "pick", pick)
    monkeypatch.setattr(plan_node, "wants_projection", lambda q, d: False)
    monkeypatch.setattr(plan_node, "is_projection_table", lambda t: False)
    monkeypatch.setattr(cells, "same_table_pairs", lambda *a: [])
    state = {**_state(), "pick": {"tbl_id": "T0", "fallback": ["F1", "F2"]}}
    asyncio.run(cells.cells(state))
    assert seen["F1"] == [None] and seen["F2"] == [None]
    budgets = [*seen["T0"], *seen["T9"]]
    assert len(budgets) == 3 and all(b is not None for b in budgets)
    assert all(b is budgets[0] for b in budgets)
