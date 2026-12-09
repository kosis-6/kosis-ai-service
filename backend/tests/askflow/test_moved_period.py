"""방법 C (12/09): 사용자가 정한 해가 표에 없어 가까운 해로 바꿔 읽은 값으로는 비교하지 않는다.

값은 지어낸 것 (평가 문항 문장 · 값은 넣지 않음).
"""

import asyncio
from datetime import date

from app.askflow.exec import ondemand
from app.askflow.exec.frame import Frame, Key
from app.askflow.exec.run import run_steps
from app.askflow.nodes.compute import _moved_results

TODAY = date(2026, 12, 9)


def F(cells: dict) -> Frame:
    return Frame({Key(*k): v for k, v in cells.items()}, unit="명")


MOVED = "그 해(1990) 자료가 없어 가장 가까운 2000 값"


def test_change_with_moved_endpoint_is_not_computed():
    old = F({("전국", 2000): 100})  # 1990 을 물었는데 2000 을 읽음
    new = F({("전국", 2025): 300})
    steps = [
        {"id": "s1", "op": "change", "in": ["old", "new"]},
        {"id": "s2", "op": "pct_change", "in": ["old", "new"]},
    ]
    env, log = run_steps({"old": old, "new": new}, steps, TODAY, {"old": MOVED})
    for sid in ("s1", "s2"):
        assert env[sid].cells == {}
        assert "물은 시점의 값이 없어" in env[sid].missing[0] and MOVED in env[sid].missing[0]
    assert not log[0]["has_value"]


def test_without_moved_the_same_change_is_computed():
    old = F({("전국", 2000): 100})
    new = F({("전국", 2025): 300})
    env, _ = run_steps(
        {"old": old, "new": new}, [{"id": "s1", "op": "change", "in": ["old", "new"]}], TODAY
    )
    assert list(env["s1"].cells.values()) == [200]


def test_single_input_sum_is_kept_and_taint_flows_to_later_compare():
    months = F({("전국", 200001): 10, ("전국", 200002): 20})  # 1990년 달들 대신 2000년 달들
    new = F({("전국", 2025): 300})
    steps = [
        {"id": "s1", "op": "sum", "in": ["a"], "args": {"over": "period"}},
        {"id": "s2", "op": "pct_change", "in": ["s1", "b"]},
    ]
    env, log = run_steps({"a": months, "b": new}, steps, TODAY, {"a": MOVED})
    assert list(env["s1"].cells.values()) == [30]  # 바뀐 해의 값 하나는 보여 줌
    assert env["s2"].cells == {}
    assert _moved_results({"a": MOVED}, log) == {"a": MOVED, "s1": MOVED, "s2": MOVED}


def test_ratio_when_both_parts_moved_to_same_year_is_computed():
    """분자 · 분모가 같은 해로 바뀌었으면 그 해의 비율이다 (B4: 가까운 해로 답하고 밝힘)."""
    num = F({("서울", 2005): 45})
    den = F({("서울", 2005): 100})
    env, _ = run_steps(
        {"n": num, "d": den},
        [{"id": "s1", "op": "ratio", "in": ["n", "d"], "args": {"scale": 100}}],
        TODAY,
        {
            "n": "그 해(2000) 자료가 없어 가장 가까운 2005 값",
            "d": "그 해(2000) 자료가 없어 가장 가까운 2005 값",
        },
    )
    assert list(env["s1"].cells.values()) == [45.0]


def test_ratio_mixing_moved_and_exact_value_is_not_computed():
    num = F({("서울", 2005): 45})  # 2000 대신 2005
    den = F({("서울", 2000): 100})
    env, _ = run_steps(
        {"n": num, "d": den},
        [{"id": "s1", "op": "ratio", "in": ["n", "d"], "args": {"scale": 100}}],
        TODAY,
        {"n": "그 해(2000) 자료가 없어 가장 가까운 2005 값"},
    )
    assert env["s1"].cells == {}


def test_exact_from_year_missing_in_series_blocks_change():
    series = F({("전국", 2000): 100, ("전국", 2010): 150, ("전국", 2025): 300})
    steps = [
        {
            "id": "s1",
            "op": "change",
            "in": ["a"],
            "args": {"from": {"kind": "year", "year": 1995}, "to": {"kind": "year", "year": 2025}},
        }
    ]
    env, _ = run_steps({"a": series}, steps, TODAY)
    assert env["s1"].cells == {} and "1995" in env["s1"].missing[0]


def test_relative_from_year_still_uses_nearest():
    """'10년 전'처럼 상대 시점은 원래 대략이라 가까운 해로 계산한다 (막지 않음)."""
    series = F({("전국", 2015): 100, ("전국", 2025): 130})
    steps = [
        {
            "id": "s1",
            "op": "change",
            "in": ["a"],
            "args": {"from": {"kind": "years_ago", "n": 10}, "to": {"kind": "latest"}},
        }
    ]
    env, _ = run_steps({"a": series}, steps, TODAY)
    assert list(env["s1"].cells.values()) == [30]


# ── 방법 D: 값이 없는 표는 KOSIS 에서 바로 받기 ─────────────────────────────


def _patch_queue(monkeypatch, loaded: set[str], outcome: str):
    calls: dict[str, list] = {"fetch": [], "enqueue": [], "cleared": []}

    async def fake_loaded(ids):
        return {t for t in ids if t in loaded}

    async def fake_info(tbl_id):
        return {"org_id": "101"}

    async def fake_fetch(tbl_id, org_id, step):
        calls["fetch"].append((tbl_id, org_id))
        if outcome == "loaded":
            loaded.add(tbl_id)
        return outcome

    async def fake_enqueue(tbl_id, reason):
        calls["enqueue"].append((tbl_id, reason))
        return {}

    monkeypatch.setattr(ondemand, "ENABLED", True)
    monkeypatch.setattr(ondemand, "_loaded", set())
    monkeypatch.setattr(ondemand.load_queue, "loaded", fake_loaded)
    monkeypatch.setattr(ondemand.load_queue, "table_info", fake_info)
    monkeypatch.setattr(ondemand.load_queue, "enqueue", fake_enqueue)
    monkeypatch.setattr(ondemand.table_cache, "fetch_now", fake_fetch)
    monkeypatch.setattr(ondemand, "clear_caches", lambda: calls["cleared"].append(1))
    return calls


def test_missing_table_is_fetched_and_caches_cleared(monkeypatch):
    calls = _patch_queue(monkeypatch, set(), "loaded")
    note = asyncio.run(ondemand.ensure_loaded("DT_X"))
    assert calls["fetch"] == [("DT_X", "101")] and calls["cleared"] == [1]
    assert "KOSIS 에서 받아 적재" in note
    assert asyncio.run(ondemand.ensure_loaded("DT_X")) is None  # 두 번째는 받지 않음
    assert len(calls["fetch"]) == 1


def test_loaded_table_is_not_fetched(monkeypatch):
    calls = _patch_queue(monkeypatch, {"DT_Y"}, "loaded")
    assert asyncio.run(ondemand.ensure_loaded("DT_Y")) is None
    assert calls["fetch"] == []


def test_too_big_table_goes_to_queue(monkeypatch):
    calls = _patch_queue(monkeypatch, set(), "too_big")
    note = asyncio.run(ondemand.ensure_loaded("DT_Z"))
    assert calls["enqueue"] == [("DT_Z", "question")] and calls["cleared"] == []
    assert "too_big" in note


def test_fetch_off_does_nothing(monkeypatch):
    calls = _patch_queue(monkeypatch, set(), "loaded")
    monkeypatch.setattr(ondemand, "ENABLED", False)
    assert asyncio.run(ondemand.ensure_loaded("DT_X")) is None and calls["fetch"] == []
