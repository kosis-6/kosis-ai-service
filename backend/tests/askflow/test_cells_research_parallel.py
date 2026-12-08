"""칸 고르기 c단계(값마다 다시 검색)는 값끼리 동시에, 결과는 값 순서대로 (12/07)"""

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
        await asyncio.sleep(WAIT)  # 값마다 검색이 오래 걸려도 서로 기다리지 않는다
        return {"search": {"candidates": [{"tbl_id": "T1"}]}}

    async def pick(sub):
        return {"pick": {"tbl_id": "T1" if "XAAX" in sub["route"]["question_full"] else "T2"}}

    async def ask_table(question, t, values, calc):
        if t == "T0":
            return {}, []  # a 단계: 못 찾음 → 두 값 모두 c 단계로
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
    assert took < WAIT * 1.8  # 차례로였다면 2 × WAIT 이상
    c_rounds = [e for e in out["cells"]["log"] if e["round"] == "c"]
    assert [e["value"] for e in c_rounds] == ["a", "b"]  # 값 순서대로 합침
    assert (
        out["cells"]["found"]["a"]["table"] == "T1" and out["cells"]["found"]["b"]["table"] == "T2"
    )
    assert out["cells"]["missing"] == []
