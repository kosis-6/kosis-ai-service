import asyncio
import os
from datetime import date

import numpy as np
import psycopg
import pytest

from pipeline import build_families as bf
from pipeline import catalog_sync as cs
from pipeline import load_catalog, refresh_check

CENSUS = ("국가데이터처", "인구총조사", "국가데이터처,「인구총조사」")


class NoWait:
    def __init__(self, per_minute=0):
        pass

    async def wait(self):
        return None


def _table(tbl_id, name, stat="1962001", sent="2026-11-24"):
    return {"ORG_ID": "101", "TBL_ID": tbl_id, "TBL_NM": name, "STAT_ID": stat, "SEND_DE": sent}


def _item(obj, obj_name, item, name, sn=None, unit=None):
    row = {"OBJ_ID": obj, "OBJ_NM": obj_name, "ITM_ID": item, "ITM_NM": name}
    return {**row, **({"OBJ_ID_SN": sn} if sn else {}), **({"UNIT_NM": unit} if unit else {})}


ITEMS = [
    _item("ITEM", "항목", "T1", "인구", unit="명"),
    _item("A", "행정구역별(시도)", "00", "전국", "1"),
    _item("A", "행정구역별(시도)", "11", "서울특별시", "1"),
    _item("A", "행정구역별(시도)", "21", "부산광역시", "1"),
    _item("B", "성별", "0", "계", "2"),
    _item("B", "성별", "1", "남자", "2"),
    _item("B", "성별", "2", "여자", "2"),
]
PERIODS = [{"PRD_SE": "5년", "STRT_PRD_DE": "2025", "END_PRD_DE": "2025"}]


def _listed(tbl_id, stat="1962001", sent=date(2026, 11, 24), name="표"):
    path = {
        "level": 3,
        "path": f"주제별통계 > 인구 > {name}",
        "list_id": "A",
        "list_id_path": ["A"],
    }
    return cs.Listed(tbl_id, "101", name, stat, sent, [path])


def _known(loaded=False, added=date(2026, 11, 5), source=CENSUS):
    return cs.Known(added, loaded, source)


def test_list_tables_walks_every_list_and_survives_a_failed_one(monkeypatch) -> None:
    lists = {
        "A": [{"LIST_ID": "A_4", "LIST_NM": "인구총조사"}, {"LIST_ID": "A_9", "LIST_NM": "막힘"}],
        "A_4": [
            {"LIST_ID": "A_4_1", "LIST_NM": "통근  통학"},
            _table("T1", "성별 인구 "),
            {"LIST_ID": "A", "LIST_NM": "되돌아오는 목록"},
        ],
        "A_4_1": [_table("T1", "성별 인구"), _table("T2", "통근 인구", sent="")],
    }

    async def call(client, path, params, pause):
        if params["parentListId"] == "A_9":
            raise RuntimeError("40: 호출 초과 (https://x?apiKey=SECRET)")
        return lists[params["parentListId"]]

    monkeypatch.setattr("scripts.collect_kosis.call", call)
    found, failed = asyncio.run(cs.list_tables(None, NoWait()))
    assert failed == 1 and sorted(found) == ["T1", "T2"]
    assert [p["path"] for p in found["T1"].paths] == [
        "주제별통계 > 인구 > 인구총조사 > 성별 인구",
        "주제별통계 > 인구 > 인구총조사 > 통근 통학 > 성별 인구",
    ]
    assert found["T1"].sent_on == date(2026, 11, 24) and found["T2"].sent_on is None
    assert found["T2"].paths[0]["list_id_path"] == ["A", "A_4", "A_4_1"]


def test_pick_new_tables_and_unloaded_tables_sent_again() -> None:
    listed = {
        "NEW": _listed("NEW"),
        "OLD": _listed("OLD", sent=date(2026, 1, 2)),
        "SENT": _listed("SENT"),
        "LOADED": _listed("LOADED"),
        "NO_DATE": _listed("NO_DATE", sent=None),
    }
    known = {t: _known(loaded=t == "LOADED") for t in ("OLD", "SENT", "LOADED", "NO_DATE", "GONE")}
    assert cs.pick(listed, known) == (["NEW"], ["SENT"])


def test_source_is_shared_by_tables_of_the_same_statistics() -> None:
    moi = ("행정안전부", "주민등록인구현황", "행정안전부,「주민등록인구현황」")
    listed = {"A": _listed("A"), "B": _listed("B", stat="2008001"), "C": _listed("C", stat="")}
    known = {"A": _known(), "B": _known(source=moi), "C": _known(), "GONE": _known()}
    assert cs.known_sources(listed, known) == {("101", "1962001"): CENSUS, ("101", "2008001"): moi}


def test_catalog_periods_use_the_same_form_as_the_catalog() -> None:
    rows = [
        {"PRD_SE": "년", "STRT_PRD_DE": "1992", "END_PRD_DE": "2025"},
        {"PRD_SE": "월", "STRT_PRD_DE": "2011.01", "END_PRD_DE": "2026.09"},
        {"PRD_SE": "분기", "STRT_PRD_DE": "1981 1/4", "END_PRD_DE": "2026 2/4"},
        {"PRD_SE": "부정기", "STRT_PRD_DE": "2015", "END_PRD_DE": "2015"},
    ]
    assert [(p["start"], p["end"]) for p in cs.catalog_periods(rows)] == [
        ("1992", "2025"),
        ("201101", "202609"),
        ("198101", "202602"),
        ("2015", "2015"),
    ]


def test_make_record_fills_what_search_needs() -> None:
    record = cs.make_record(_listed("T1", name="성별 인구-시도"), CENSUS, ITEMS, PERIODS, [])
    assert set(load_catalog.COLUMNS) <= set(record)
    assert record["table_name"] == "성별 인구-시도" and record["survey_name"] == "인구총조사"
    assert (record["start_year"], record["end_year"]) == (2025, 2025)
    assert record["period"] == "5년 (2025 ~ 2025)" and record["cycles"] == ["5년"]
    assert record["region_levels"] == ["시도"] and record["sex_coverage"] == "both"
    assert record["has_total"] is True


def test_records_that_cannot_be_read_are_left_for_the_next_day(monkeypatch) -> None:
    async def meta(client, limiter, kind, org_id, tbl_id):
        if tbl_id == "BAD":
            raise RuntimeError("21: 잘못된 요청 (https://x?apiKey=SECRET)")
        if kind == "PRD" and tbl_id == "NO_PERIOD":
            return []
        return {"ITM": ITEMS, "PRD": PERIODS, "CMMT": []}[kind]

    monkeypatch.setattr(cs, "_meta", meta)
    targets = [_listed("BAD"), _listed("NO_PERIOD"), _listed("OK")]
    records, failed = asyncio.run(
        cs.read_records(None, NoWait(), targets, {("101", "1962001"): CENSUS})
    )
    assert [r["tbl_id"] for r in records] == ["OK"] and failed == ["BAD", "NO_PERIOD"]


def test_unknown_statistics_read_their_source(monkeypatch) -> None:
    async def meta(client, limiter, kind, org_id, tbl_id):
        return {"ORG": [{"ORG_NM": "법무부"}], "SOURCE": [{"JOSA_NM": "「새조사」"}]}[kind]

    monkeypatch.setattr(cs, "_meta", meta)
    got = asyncio.run(cs._source(None, NoWait(), _listed("T")))
    assert got == ("법무부", "새조사", "법무부,「새조사」")


def test_match_shape_drops_values_only_when_the_catalog_has_none() -> None:
    record = {"classifications": [{"name": "성별", "values": ["계"], "sample_values": ["계"]}]}
    cs.match_shape([record], with_values=True)
    assert "values" in record["classifications"][0]
    cs.match_shape([record], with_values=False)
    assert record["classifications"][0] == {"name": "성별", "sample_values": ["계"]}


@pytest.fixture
def steps(monkeypatch) -> dict:
    state = {"known": {"OLD": _known()}, "saved": None, "embedded": 0}

    async def list_tables(client, limiter):
        return {"OLD": _listed("OLD", sent=None), "NEW": _listed("NEW")}, 0

    async def read_records(client, limiter, targets, sources):
        return [cs.make_record(t, CENSUS, ITEMS, PERIODS, []) for t in targets], []

    async def embed(texts, model):
        state["embedded"] += len(texts)
        if state.get("no_vector"):
            raise RuntimeError("42901")
        return [[3.0, 4.0]]

    def save(records, docs, vectors, new):
        state["saved"] = ([r["tbl_id"] for r in records], list(new))
        assert np.allclose(vectors, [[0.6, 0.8]]) and "인구총조사" in docs[0]
        return {"total": 2, "inserted": 1, "updated": 0, "deleted": 0, "families": 1, "queued": 1}

    def with_pg(fn, *args):
        return state["known"] if fn is cs.known_tables else False

    monkeypatch.setattr(cs, "list_tables", list_tables)
    monkeypatch.setattr(cs, "read_records", read_records)
    monkeypatch.setattr("app.services.llm.embedding.embed", embed)
    monkeypatch.setattr("scripts.collect_all.RateLimiter", NoWait)
    monkeypatch.setattr(cs, "_save_together", save)
    monkeypatch.setattr(refresh_check, "_with_pg", with_pg)
    return state


def test_sync_saves_new_tables(steps) -> None:
    result = asyncio.run(cs.sync())
    assert steps["saved"] == (["NEW"], ["NEW"]) and steps["embedded"] == 1
    assert result["new"] == ["NEW"] and result["queued"] == 1


def test_tables_without_a_vector_are_left_for_the_next_day(steps) -> None:
    steps["no_vector"] = True
    assert asyncio.run(cs.sync())["failed"] == ["NEW"]
    assert steps["saved"] is None


def test_sync_dry_run_and_empty_catalog_save_nothing(steps) -> None:
    assert asyncio.run(cs.sync(dry_run=True))["new"] == ["NEW"]
    steps["known"] = {}
    assert asyncio.run(cs.sync())["new"] == []
    assert steps["saved"] is None and steps["embedded"] == 0


def test_nightly_check_finds_new_tables_first_and_goes_on_when_it_fails(monkeypatch) -> None:
    order = []

    async def sync():
        order.append("새 표")
        raise RuntimeError("목록 없음")

    async def check_all():
        order.append("갱신 확인")

    monkeypatch.setattr(cs, "sync", sync)
    monkeypatch.setattr(refresh_check, "check_all", check_all)
    asyncio.run(refresh_check._safe_check())
    assert order == ["새 표", "갱신 확인"]


def _row(tbl_id, family_id):
    return {"tbl_id": tbl_id, "family_id": family_id}


def test_keep_ids_gives_old_families_their_old_numbers() -> None:
    rows = [_row("A", "FAM_0001"), _row("B", "FAM_0002"), _row("B2", "FAM_0002")]
    rows += [_row("N", "FAM_0003"), _row("C", "FAM_0004")]
    bf.keep_ids(rows, {"A": "FAM_0001", "B": "FAM_0002", "C": "FAM_0003"})
    got = {r["tbl_id"]: r["family_id"] for r in rows}
    assert got == {
        "A": "FAM_0001",
        "B": "FAM_0002",
        "B2": "FAM_0002",
        "C": "FAM_0003",
        "N": "FAM_0004",
    }


def test_keep_ids_when_a_family_splits_or_joins() -> None:
    split = [_row("A", "FAM_0001"), _row("B", "FAM_0001"), _row("C", "FAM_0002")]
    bf.keep_ids(split, {"A": "FAM_0007", "B": "FAM_0007", "C": "FAM_0007"})
    assert [r["family_id"] for r in split] == ["FAM_0007", "FAM_0007", "FAM_0008"]
    joined = [_row("A", "FAM_0001"), _row("B", "FAM_0001"), _row("C", "FAM_0001")]
    bf.keep_ids(joined, {"A": "FAM_0002", "B": "FAM_0005", "C": "FAM_0005"})
    assert {r["family_id"] for r in joined} == {"FAM_0005"}


@pytest.fixture
def pg():
    con = psycopg.connect(os.environ["DATABASE_URL"].replace("+psycopg", ""))
    try:
        yield con
    finally:
        con.rollback()
        con.close()


@pytest.mark.needs_data
def test_save_adds_one_table_and_keeps_the_others(pg) -> None:
    bf.update(pg, bf.build(bf.fetch_tables(pg)))
    before = dict(pg.execute("select tbl_id, family_id from catalog.table_families").fetchall())
    record = cs.make_record(_listed("TEST_NEW", name="시험용 새 표"), CENSUS, ITEMS, PERIODS, [])
    vectors = np.ones((1, 1024), dtype=np.float32)
    saved = cs.save(pg, [record], ["시험용 새 표"], vectors, ["TEST_NEW"])
    assert (saved["inserted"], saved["deleted"], saved["queued"]) == (1, 0, 1)
    after = dict(pg.execute("select tbl_id, family_id from catalog.table_families").fetchall())
    assert after.pop("TEST_NEW") not in before.values()
    assert after == before
    job = pg.execute(
        "select reason, status from app.load_jobs where tbl_id = 'TEST_NEW'"
    ).fetchone()
    assert job == ("update", "queued")
    stored = pg.execute("select model from catalog.table_embeddings where tbl_id = 'TEST_NEW'")
    assert stored.fetchone()[0] == "bge-m3"
