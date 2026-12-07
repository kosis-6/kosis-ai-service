"""조회(fetch) 단위 시험: DB 대신 가짜 표 (평가 문항 없음, 값은 지어낸 것)."""

from datetime import date

import pytest

from app.askflow.exec import catalog, fetch
from app.askflow.exec.catalog import Axis, Code
from app.askflow.exec.frame import Key

TODAY = date(2026, 12, 5)
AXES = (
    Axis(0, "항목", False, (Code(1, "인구", "인구", 1),)),
    Axis(
        1,
        "행정구역별",
        True,
        (
            Code(10, "전국", "전국", 1),
            Code(11, "가도", "가도", 1),
            Code(12, "나시", "가도 > 나시", 2),
            Code(13, "다구", "가도 > 나시 > 다구", 3),
            Code(14, "중구", "가도 > 중구", 2),
            Code(15, "중구", "라도 > 중구", 2),
        ),
    ),
    Axis(
        2,
        "연령별",
        False,
        (
            Code(20, "계", "계", 1),
            Code(21, "65-69세", "65-69세", 1),
            Code(22, "70세이상", "70세이상", 1),
        ),
    ),
)
ROWS = [  # period, value, flag, c1, c2
    (2025, 100, None, 11, 21),
    (2025, 50, None, 11, 22),
    (2025, 30, None, 12, 21),
    (2025, None, "X", 12, 22),
    (2025, None, "-", 14, 21),
    (2025, 4, None, 14, 22),
    (2025, None, "-", 15, 21),
    (2025, None, "-", 15, 22),
    (2024, 90, None, 11, 21),
]


@pytest.fixture(autouse=True)
def fake_db(monkeypatch):
    monkeypatch.setattr(catalog, "axes", lambda t: AXES)
    monkeypatch.setattr(catalog, "cells_with_values", lambda t, i, d: frozenset())
    monkeypatch.setattr(catalog, "tbl_key", lambda t: 1)
    monkeypatch.setattr(catalog, "periods", lambda t, item=None: {"A": (2024, 2025)})
    monkeypatch.setattr(catalog, "region_names", lambda t: {})
    monkeypatch.setattr(catalog, "units", lambda t: {"인구": "천명"})

    def rows(sql, params):
        _, _, _, periods, c1, c2 = params
        return [
            {
                "period": p,
                "value": v,
                "flag": f,
                "c1": a,
                "c2": b,
                "c3": None,
                "c4": None,
                "c5": None,
            }
            for p, v, f, a, b in ROWS
            if p in periods and a in c1 and b in c2
        ]

    monkeypatch.setattr(fetch, "rows", rows)


def spec(regions, ages, **kw):
    return fetch.CellSpec("T", 1, {1: regions, 2: ages}, kw.pop("period", {"kind": "latest"}), **kw)


def test_sum_ages_keep_regions_and_base_unit():
    got = fetch.fetch(spec([11, 14], [21, 22]), TODAY).frame
    assert got.unit == "명"
    assert got.cells[Key("가도", 2025)] == 150_000  # (100 + 50) 천 명
    assert (
        got.cells[Key("가도 > 중구", 2025)] == 4_000
    )  # '-' 는 더할 때 0, 중구는 이름이 겹쳐 경로로


def test_x_cell_makes_value_missing():
    got = fetch.fetch(spec([12], [21, 22]), TODAY).frame
    assert got.cells[Key("나시", 2025)] is None and any("비공개" in m for m in got.missing)


def test_dash_only_is_not_applicable():
    got = fetch.fetch(spec([15], [21, 22]), TODAY).frame
    assert got.cells[Key("라도 > 중구", 2025)] is None and any(
        "해당 없음" in m for m in got.missing
    )


def test_missing_year_uses_nearest_and_source_says_so():
    got = fetch.fetch(spec([11], [21], period={"kind": "year", "year": 2023}), TODAY)
    assert got.resolved.periods == [2024] and "가장 가까운" in got.frame.source[0]


def test_each_label_axis_splits_ages():
    got = fetch.fetch(spec([11], [21, 22], each={1, 2}), TODAY).frame
    assert got.cells[Key("가도", 2025, "65-69세")] == 100_000


def test_check_rejects_unset_axis_overlap_and_unknown_code():
    assert any("칸을 정하지 않음" in e for e in fetch.check(fetch.CellSpec("T", 1, {1: [11]}, {})))
    over = fetch.check(spec([12, 13], [20], each={2}))  # 지역을 더하는데 나시와 그 아래 다구
    assert any("겹침" in e for e in over)
    assert any("없는 칸" in e for e in fetch.check(spec([99], [20])))
    with pytest.raises(fetch.FetchError):
        fetch.fetch(fetch.CellSpec("T", 1, {1: [11]}, {"kind": "latest"}), TODAY)


def test_partial_sum_and_absent_cell_are_reported(monkeypatch):
    got = fetch.fetch(
        spec([11, 13], [20, 21, 22]), TODAY
    ).frame  # 20(계)는 줄이 없음 · 13은 아예 없음
    assert got.cells[Key("가도", 2025)] is None
    assert any("3개 중 2개만" in m for m in got.missing)
    assert got.cells[Key("다구", 2025)] is None and any("표에 값이 없음" in m for m in got.missing)


def test_region_uses_standard_name(monkeypatch):
    monkeypatch.setattr(catalog, "region_names", lambda t: {11: "표준가도"})
    got = fetch.fetch(spec([11], [21, 22]), TODAY).frame
    assert Key("표준가도", 2025) in got.cells


def test_check_flags_chosen_cells_without_values(monkeypatch):
    # 소계 '가도'에는 값이 없고 아래 칸 '나시'에만 있는 표
    monkeypatch.setattr(catalog, "cells_with_values", lambda t, i, d: frozenset({12, 21, 22}))
    errs = fetch.check(spec([11], [21]))
    assert any("값이 없음" in e and "나시" in e for e in errs)
    assert not fetch.check(spec([12], [21]))
