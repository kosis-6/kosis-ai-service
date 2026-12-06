import asyncio

import pytest

from app.askflow import llm
from app.askflow.nodes import pick as pick_node
from app.askflow.nodes import plan as plan_node

CANDS = [f"T{i}" for i in range(1, 11)]


@pytest.mark.parametrize(
    "raw,want",
    [("3", "T3"), ("후보 3", "T3"), ("[10]", "T10"), ("none", None), ("11", None), ("", None)],
)
def test_chosen(raw, want):
    assert pick_node._chosen(raw, CANDS) == want


def test_pick_node_fallback_excludes_chosen(monkeypatch):
    async def chat_json(system, user, schema, **kw):
        assert "[후보 1] T1" in user and "질문: 서울 인구" in user
        return llm.LLMResult({"pick": "2", "why": "w"}, "fake", [])

    monkeypatch.setattr(pick_node, "chat_json", chat_json)
    monkeypatch.setattr(pick_node.tables, "describe", lambda t: f"desc {t}")
    state = {
        "route": {"question_full": "서울 인구", "route": "numeric"},
        "search": {"candidates": [{"tbl_id": t} for t in CANDS]},
    }
    out = asyncio.run(pick_node.pick(state))["pick"]
    assert out["tbl_id"] == "T2" and out["fallback"] == ["T1", "T3", "T4", "T5", "T6"]


def test_system_prompt_lists_every_op_and_period_kind():
    text = plan_node.system_prompt()
    for name in plan_node.OPS:
        assert f"- {name}:" in text
    for kind in plan_node.period.KINDS:
        assert f'"kind": "{kind}"' in text
    assert "{ops}" not in text and "{periods}" not in text


def _state(plan, attempts):
    return {"route": {"question_full": "작년 출생아 수"}, "plan": plan, "plan_attempts": attempts}


def test_check_rejects_computed_year_and_retries():
    bad = {
        "restated": "q",
        "shape": "value",
        "status": "ready",
        "values": [
            {
                "id": "v",
                "measure": "출생아 수",
                "unit_kind": "count",
                "region": "all",
                "period": {"kind": "year", "year": 2025},
            }
        ],
        "steps": [],
        "output": {"show": [{"from": "v"}]},
    }
    state = _state(bad, 1)
    state.update(plan_node.check(state))
    assert any("2025" in e for e in state["plan_errors"])
    assert plan_node.next_after_check(state) == "retry"
    state["plan_attempts"] = plan_node.MAX_ATTEMPTS
    assert plan_node.next_after_check(state) == "fail"


def test_check_passes_relative_period():
    good = {
        "restated": "q",
        "shape": "value",
        "status": "ready",
        "values": [
            {
                "id": "v",
                "measure": "출생아 수",
                "unit_kind": "count",
                "region": "all",
                "period": {"kind": "last_year"},
            }
        ],
        "steps": [],
        "output": {"show": [{"from": "v"}]},
    }
    state = _state(good, 1)
    state.update(plan_node.check(state))
    assert state["plan_errors"] == [] and plan_node.next_after_check(state) == "ok"


def test_pick_no_candidates_skips_llm(monkeypatch):
    async def boom(*a, **k):
        raise AssertionError("LLM을 부르면 안 됨")

    monkeypatch.setattr(pick_node, "chat_json", boom)
    state = {"route": {"question_full": "q", "route": "numeric"}, "search": {"candidates": []}}
    out = asyncio.run(pick_node.pick(state))["pick"]
    assert out["tbl_id"] is None


def test_plan_schema_lets_model_write_every_planned_field():
    # 출력 틀에 없는 칸은 vLLM이 쓰지 못하게 막는다 — 프롬프트가 쓰라고 한 칸은 모두 틀에 있어야 함
    props = set(plan_node.SCHEMA["properties"])
    assert {"clarify", "assumptions", "metrics", "values", "steps", "output"} <= props


def test_same_point_errors_resolves_periods_in_table(monkeypatch):
    """'최신'과 '작년'이 그 표에서 같은 해로 풀리면 이유를 돌려준다 (12/06)"""
    from datetime import date

    from app.askflow.nodes import plan as plan_node

    monkeypatch.setattr(
        plan_node.catalog, "periods", lambda t, item=None: {"A": (2023, 2024, 2025)}
    )
    v = {"measure": "혼인 건수", "unit_kind": "count", "region": "all", "table": "T"}
    p = {
        "values": [{**v, "id": "now", "period": {"kind": "latest"}},
                   {**v, "id": "prev", "period": {"kind": "last_year"}}],
        "steps": [{"id": "s1", "op": "change", "in": ["prev", "now"], "args": {}}],
    }  # fmt: skip
    errs = plan_node.same_point_errors(p, date(2026, 12, 6))
    assert errs and "2025" in errs[0]
    assert not plan_node.same_point_errors(p, date(2025, 12, 6))  # 2025년이면 작년=2024 ≠ 최신
