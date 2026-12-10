import asyncio

import pytest

from app.askflow.exec import ondemand
from app.services.statistics import load_queue, table_cache


@pytest.fixture
def kosis(monkeypatch: pytest.MonkeyPatch) -> dict:
    state = {"loaded": {"DT_LOADED"}, "fetched": [], "queued": [], "outcome": "loaded"}

    async def loaded(ids):
        return {t for t in ids if t in state["loaded"]}

    async def ensure_loaded(tbl_id, trace=None, **kw):
        state["fetched"].append(tbl_id)
        if state["outcome"] == "skipped":
            trace["fetch_skipped"] = "최근에 받지 못한 표"
            return "too_big"
        return state["outcome"]

    async def enqueue(tbl_id, reason):
        state["queued"].append((tbl_id, reason))
        return {"id": 1}

    monkeypatch.setattr(ondemand, "ENABLED", True)
    monkeypatch.setattr(ondemand, "_loaded", set())
    monkeypatch.setattr(load_queue, "loaded", loaded)
    monkeypatch.setattr(load_queue, "enqueue", enqueue)
    monkeypatch.setattr(table_cache, "ensure_loaded", ensure_loaded)
    return state


def test_loaded_table_is_not_fetched(kosis) -> None:
    budget = ondemand.Budget()
    assert asyncio.run(ondemand.ensure_loaded("DT_LOADED", budget)) is None
    assert kosis["fetched"] == [] and budget.left == ondemand.MAX_PER_QUESTION


def test_missing_table_is_fetched_once(kosis) -> None:
    budget = ondemand.Budget()
    note = asyncio.run(ondemand.ensure_loaded("DT_NEW", budget))
    assert "받아 적재" in note and kosis["fetched"] == ["DT_NEW"]
    assert budget.left == ondemand.MAX_PER_QUESTION - 1
    assert asyncio.run(ondemand.ensure_loaded("DT_NEW", budget)) is None
    assert kosis["fetched"] == ["DT_NEW"]


def test_no_budget_means_no_fetch(kosis) -> None:
    """후보 표를 한꺼번에 묻는 차례는 budget 없이 불러 받지 않는다."""
    assert asyncio.run(ondemand.ensure_loaded("DT_NEW", None)) is None
    assert kosis["fetched"] == [] and kosis["queued"] == []


def test_over_budget_tables_only_go_to_queue(kosis) -> None:
    budget = ondemand.Budget(left=0)
    note = asyncio.run(ondemand.ensure_loaded("DT_NEW", budget))
    assert "대기열에만" in note
    assert kosis["fetched"] == [] and kosis["queued"] == [("DT_NEW", "question")]


def test_table_not_fetched_says_why(kosis) -> None:
    kosis["outcome"] = "too_big"
    note = asyncio.run(ondemand.ensure_loaded("DT_BIG", ondemand.Budget()))
    assert "too_big" in note and "대기열" in note


@pytest.mark.parametrize("outcome", ["skipped", "unlisted"])
def test_no_kosis_call_does_not_use_budget(kosis, outcome) -> None:
    """최근에 못 받은 표 · 목록에 없는 표는 KOSIS를 부르지 않아 받을 수 있는 수를 쓰지 않는다."""
    kosis["outcome"] = outcome
    budget = ondemand.Budget()
    asyncio.run(ondemand.ensure_loaded("DT_BIG", budget))
    assert budget.left == ondemand.MAX_PER_QUESTION


def test_askflow_caches_clear_when_tables_load(monkeypatch) -> None:
    """작업기 · 바로 받기로 표가 적재되면 askflow 가 '값 없음'으로 기억한 캐시도 비운다."""
    from app.askflow.exec import catalog
    from app.services.statistics import lookup

    keys = iter([None, 7])
    monkeypatch.setattr(
        catalog, "rows", lambda sql, params: [{"tbl_key": k} for k in [next(keys)] if k]
    )
    monkeypatch.setattr(lookup, "TABLE_CACHES", ())
    monkeypatch.setattr(lookup, "_forget_search_tables", lambda: None)
    catalog.tbl_key.cache_clear()
    assert catalog.tbl_key("DT_NEW") is None
    assert catalog.tbl_key("DT_NEW") is None
    lookup.clear_table_caches()
    assert catalog.tbl_key("DT_NEW") == 7
    catalog.tbl_key.cache_clear()
