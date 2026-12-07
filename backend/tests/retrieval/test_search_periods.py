import asyncio

from app.services.retrieval import search as se
from app.services.statistics import lookup


def table(tbl_id, family, start, end):
    return {
        "tbl_id": tbl_id,
        "family_id": family,
        "start_year": start,
        "end_year": end,
        "edition": f"{start}~{end}",
    }


def test_family_last_year_is_latest_end_in_family():
    ts = [table("A", "F", 2010, 2020), table("B", "F", 2015, 2024), table("C", None, 2000, 2005)]
    se._set_family_last_year(ts)
    assert [t["family_last_year"] for t in ts] == [2024, 2024, 2005]


def test_reload_refreshes_periods_in_place(monkeypatch):
    tables = [table("A", "F", 2023, 2024)]
    se._set_family_last_year(tables)
    vectors = object()
    calls = []

    async def no_check():
        return None

    async def no_change():
        return False

    async def fake_refresh(ts):
        calls.append(ts)
        ts[0]["end_year"], ts[0]["edition"] = 2025, "2023~2025"
        se._set_family_last_year(ts)

    monkeypatch.setattr(se, "_tables", tables)
    monkeypatch.setattr(se, "_vectors", vectors)
    monkeypatch.setattr(se, "_periods_stale", False)
    monkeypatch.setattr(se, "_check_reloaded", no_check)
    monkeypatch.setattr(se, "_refresh_periods", fake_refresh)
    monkeypatch.setattr(se, "_catalog_changed", no_change)

    assert asyncio.run(se.load_tables()) is tables
    assert calls == []

    lookup.clear_table_caches()
    assert asyncio.run(se.load_tables()) is tables
    assert se._vectors is vectors
    assert (tables[0]["end_year"], tables[0]["edition"]) == (2025, "2023~2025")
    assert tables[0]["family_last_year"] == 2025

    asyncio.run(se.load_tables())
    assert len(calls) == 1


def test_reload_reads_the_catalog_again_when_tables_were_added(monkeypatch):
    orders = []

    async def no_check():
        return None

    async def changed():
        return True

    async def read(order):
        orders.append(order)
        se._tables = [table("A", "F", 2020, 2020), table("N", "F", 2025, 2025)]

    monkeypatch.setattr(se, "_tables", [table("A", "F", 2020, 2020)])
    monkeypatch.setattr(se, "_periods_stale", True)
    monkeypatch.setattr(se, "_check_reloaded", no_check)
    monkeypatch.setattr(se, "_catalog_changed", changed)
    monkeypatch.setattr(se, "_read_tables", read)
    assert [t["tbl_id"] for t in asyncio.run(se.load_tables())] == ["A", "N"]
    assert orders == [["A"]] and se._periods_stale is False


def test_old_tables_stay_when_reading_the_catalog_fails(monkeypatch):
    async def no_check():
        return None

    async def broken():
        raise OSError("연결 끊김")

    tables = [table("A", "F", 2020, 2020)]
    monkeypatch.setattr(se, "_tables", tables)
    monkeypatch.setattr(se, "_periods_stale", True)
    monkeypatch.setattr(se, "_check_reloaded", no_check)
    monkeypatch.setattr(se, "_catalog_changed", broken)
    assert asyncio.run(se.load_tables()) is tables
    assert se._periods_stale is True


def test_mean_scores_when_tables_were_added_between_two_scores():
    assert se.mean_scores([0.2, 0.4], [0.4, 0.8, 0.9]) == [0.30000000000000004, 0.6000000000000001]
