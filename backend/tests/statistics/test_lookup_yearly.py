import inspect
import re
import sqlite3
from contextlib import closing

import pytest

from app.services.statistics import indicators, lookup
from app.services.statistics.queries import lookup_cells, lookup_metadata, lookup_series
from app.services.table_binding import dynamic_indicator


def test_item_years_reads_yearly_rows_only(monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(lookup, "_in", lambda *a: ("item_key in (?)", [1]))
    monkeypatch.setattr(lookup, "_tbl_key", lambda tbl: 7)

    def rows(sql, params):
        seen.append(sql)
        return [{"lo": 1, "hi": 2}]

    monkeypatch.setattr(lookup, "_rows", rows)
    lookup._item_years_db.__wrapped__("DT_TEST", ("T1",))
    assert lookup.YEARLY in seen[0]


def test_every_stat_value_query_filters_period_type() -> None:
    # stat_value를 읽는 쿼리를 새로 만들 때 시점 종류 조건(YEARLY, 달 묶음 합은 MONTHLY)을
    # 빠뜨리지 않게 한다
    modules = (lookup, lookup_cells, lookup_metadata, lookup_series)
    source = "\n".join(inspect.getsource(module) for module in modules)
    queries = len(re.findall(r"from stat_value", source))
    filtered = re.findall(
        r"\{(?:lookup\.)?(?:YEARLY|MONTHLY)(?: if monthly else (?:lookup\.)?YEARLY)?\}", source
    )
    assert queries == len(filtered) >= 3


@pytest.mark.parametrize(
    ("region_code", "source_code", "region", "level", "expected"),
    [
        (None, None, "전국", "전국", None),
        ("00", "total", "전국", "전국", 6792),
        ("11", "local1", "서울특별시", "시도", 2396),
        ("11110", "local1", "종로구", "시군구", 2396),
    ],
)
def test_value_uses_only_mapped_regions_when_region_axis_exists(
    monkeypatch, region_code, source_code, region, level, expected
) -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            create table stat_value (
                tbl_key int, period int, prd_se text, item_key int, c1 int, value int, flag text
            );
            create table stat_dimension (tbl_key int, dim_no int, name text);
            create table stat_code (tbl_key int, dim_no int, code_key int, code text, name text);
            create table region_code_map (
                tbl_id text, src_dim int, src_code text, region_code text,
                valid_from int, valid_to int
            );
            insert into stat_dimension values (7, 0, '항목'), (7, 1, '지역');
            insert into stat_code values
                (7, 0, 1, 'T10', '인구'), (7, 1, 10, 'total', '전국'),
                (7, 1, 11, 'local1', '지역1'), (7, 1, 12, 'local2', '지역2');
            insert into stat_value (tbl_key, period, prd_se, item_key, c1, value) values
                (7, 2018, 'A', 1, 10, 6792),
                (7, 2018, 'A', 1, 11, 2396),
                (7, 2018, 'A', 1, 12, 4396);
        """)
        if region_code is not None:
            db.execute(
                "insert into region_code_map values ('DT_TEST', 1, ?, ?, null, null)",
                (source_code, region_code),
            )

        def rows(sql, params):
            return db.execute(sql.replace("::float8", ""), params).fetchall()

        regions = {
            "전국": ("00", "전국"),
            "서울특별시": ("11", "시도"),
            "종로구": ("11110", "시군구"),
            "부산광역시": ("21", "시도"),
        }

        def resolve(spec, names, year):
            return [
                {"display": name, "kind": regions[name][1], "region_code": regions[name][0]}
                for name in names
            ]

        monkeypatch.setattr(lookup, "_rows", rows)
        monkeypatch.setattr(dynamic_indicator, "_rows", rows)
        monkeypatch.setattr(lookup, "_tbl_key", lambda tbl: 7)
        monkeypatch.setattr(lookup, "_codes_db", lookup._codes_db.__wrapped__)
        monkeypatch.setattr(lookup, "_region_dim_db", lookup._region_dim_db.__wrapped__)
        monkeypatch.setattr(lookup, "_item_years_db", lookup._item_years_db.__wrapped__)
        monkeypatch.setattr(lookup, "_projection", lambda tbl: False)
        monkeypatch.setattr(lookup, "_resolve", resolve)
        metadata = {"tbl_nm": "인구", "org_nm": "시험청", "basis": ""}
        monkeypatch.setattr(lookup, "_table", lambda tbl: metadata)
        monkeypatch.setattr(dynamic_indicator, "is_projection", lambda tbl: False)
        monkeypatch.setattr(dynamic_indicator, "_unit", lambda *args: ("명", True))
        monkeypatch.setattr(indicators, "canonical_name", lambda name: None)
        monkeypatch.setattr(indicators, "find_regions", lambda text: [])
        monkeypatch.setattr(indicators, "kosis_url", lambda tbl: None)
        parsed = {"type": "value", "regions": [region], "year": 2018, "indicator": "인구"}
        spec, why = dynamic_indicator.build("DT_TEST", f"2018년 {region} 인구", parsed)
        assert spec, why
        src = spec["sources"][0]
        assert src["level"] == level and bool(src.get("national_only")) == (level == "전국")
        assert lookup.value(spec, region, 2018)["value"] == expected
        if level != "전국":
            assert lookup.value(spec, "전국", 2018)["value"] is None
            assert lookup.value(spec, "부산광역시", 2018)["value"] is None


@pytest.mark.parametrize(
    ("cells", "marks"),
    [
        # (시점, 값, 표시) — 2024 · 2025 두 해를 물음
        ([(2024, None, "X"), (2025, None, "X")], ["X", "X"]),  # 모두 비공개
        ([(2024, None, None), (2025, None, "X")], [None, "X"]),  # 그냥 빈 칸 + 비공개
        ([(2025, None, "X")], ["X", None]),  # 2024 는 행이 아예 없음
        ([(2024, 15, None), (2025, None, "X")], ["X"]),  # 값 있는 칸은 남기지 않음
    ],
)
def test_sum_marks_every_empty_cell_including_missing_rows(monkeypatch, cells, marks) -> None:
    # 11/30 #291 리뷰: X 칸과 그냥 빈 칸 · 없는 칸이 섞여도 구분할 수 있게
    # 값 없는 칸마다 표시를 남긴다
    monkeypatch.setattr(lookup, "_tbl_key", lambda tbl: 7)
    monkeypatch.setattr(lookup, "_region_dim", lambda tbl: None)
    monkeypatch.setattr(lookup, "_conds", lambda *a: (["v.item_key = ?"], [1]))
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute(
            "create table stat_value"
            " (tbl_key int, period int, prd_se text, item_key int, value real, flag text)"
        )
        db.executemany(
            "insert into stat_value values (7, ?, 'A', 1, ?, ?)", [tuple(c) for c in cells]
        )
        monkeypatch.setattr(
            lookup,
            "_rows",
            lambda sql, p: [dict(r) for r in db.execute(sql.replace("::float8", ""), p)],
        )
        flags: list = []
        token = lookup.EMPTY_FLAGS.set(flags)
        try:
            got = lookup._sum({"table": "T"}, ("11",), 2024, 2025, None, {}, None)
        finally:
            lookup.EMPTY_FLAGS.reset(token)
    assert sorted(flags, key=str) == sorted(marks, key=str)
    assert {k[0]: v for k, v in got.items()} == {y: v for y, v, _ in cells}


@pytest.mark.parametrize("collect", [True, False])
@pytest.mark.parametrize(
    ("other", "value", "marks"),
    [
        ((None, "X"), None, ["X"]),  # 더할 칸 하나가 비공개: 나머지만 더한 값을 내지 않는다
        ((None, "-"), 10.0, []),  # 해당 없음(-)은 더하지 않아도 합이 맞다
        ((5, None), 15.0, []),
    ],
)
def test_sum_with_a_hidden_cell_is_not_a_partial_sum(monkeypatch, other, value, marks, collect):
    monkeypatch.setattr(lookup, "_tbl_key", lambda tbl: 7)
    monkeypatch.setattr(lookup, "_region_dim", lambda tbl: None)
    monkeypatch.setattr(lookup, "_conds", lambda *a: (["v.item_key in (?, ?)"], [1, 2]))
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.execute(
            "create table stat_value"
            " (tbl_key int, period int, prd_se text, item_key int, value real, flag text)"
        )
        db.executemany(
            "insert into stat_value values (7, 2025, 'A', ?, ?, ?)", [(1, 10, None), (2, *other)]
        )
        monkeypatch.setattr(
            lookup,
            "_rows",
            lambda sql, p: [dict(r) for r in db.execute(sql.replace("::float8", ""), p)],
        )
        flags: list = []
        token = lookup.EMPTY_FLAGS.set(flags if collect else None)
        try:
            got = lookup._sum({"table": "T"}, ("11",), 2025, 2025, None, {}, None)
        finally:
            lookup.EMPTY_FLAGS.reset(token)
    assert got == {(2025, "00"): value}
    assert flags == (marks if collect else [])


def test_asked_months_roll_over_the_year() -> None:
    assert lookup._asked_periods(202511, 202602, True) == [202511, 202512, 202601, 202602]
    assert lookup._asked_periods(2024, 2025, False) == [2024, 2025]


def test_city_without_its_own_row_is_the_sum_of_its_districts(monkeypatch) -> None:
    """표에 통합 창원시 행이 없고 일반구 행만 있으면 그 해 일반구들의 합이 시 값이다"""
    kids = {
        "48120": [("48121", 2010, None), ("48123", 2010, None)],
        "41190": [("41192", 2024, None)],
    }
    monkeypatch.setattr(lookup, "_districts", lambda: kids)
    rows = {(2025, "48121"): 10.0, (2025, "48123"): 5.0}
    monkeypatch.setattr(lookup, "_sum", lambda src, codes, *a: dict(rows))
    args = (2025, 2025, "item_id", {}, None, None, False)
    got = {(2025, "41110"): 7.0}
    lookup._fill_cities(got, {"table": "T"}, ["41110", "48120"], *args)
    assert got == {(2025, "41110"): 7.0, (2025, "48120"): 15.0}  # 행이 있는 시는 그대로
    rows[(2025, "48123")] = None  # 일반구 하나가 비면(비공개 X 포함) 채우지 않는다
    got = {}
    lookup._fill_cities(got, {"table": "T"}, ["48120"], *args)
    assert got == {}
    got = {}  # 그 해에 없던 일반구로는 채우지 않는다
    lookup._fill_cities(
        got, {"table": "T"}, ["41190"], 2020, 2020, "item_id", {}, None, None, False
    )
    assert got == {}


def test_only_counts_and_computed_ratios_are_summed_across_regions() -> None:
    assert lookup._additive({"unit": "건"}, {})
    assert lookup._additive({"unit": "%"}, {"den_item_id": "T40"})  # 분자 · 분모를 각각 더한다
    assert not lookup._additive({"unit": "천명당"}, {})  # 공표된 비율은 더하지 않는다
    assert not lookup._additive({"unit": "%"}, {})


def test_nation_without_a_linked_row_is_the_sum_of_provinces(monkeypatch) -> None:
    """전국 행이 기준 지역에 연결되지 않은 표(national_sum)는 그 해 시도 합이 전국 값이다"""
    provinces = [("11", None, None), ("26", None, None), ("12", 2026, None)]  # 12는 2026년부터
    monkeypatch.setattr(lookup, "_provinces", lambda: provinces)
    rows = {(2025, "11"): 100.0, (2025, "26"): 50.0}
    monkeypatch.setattr(lookup, "_sum", lambda src, codes, *a: dict(rows))
    args = (2025, 2025, "item_id", {}, None, None, False)
    got: dict = {}
    lookup._fill_nation(got, {"table": "T"}, *args)
    assert got == {(2025, "00"): 150.0}
    got = {(2025, "00"): 7.0}  # 전국 행이 있으면 그대로
    lookup._fill_nation(got, {"table": "T"}, *args)
    assert got == {(2025, "00"): 7.0}
    rows[(2025, "26")] = None  # 시도 하나가 비면 채우지 않는다
    got = {}
    lookup._fill_nation(got, {"table": "T"}, *args)
    assert got == {}


@pytest.mark.needs_data
@pytest.mark.parametrize(
    ("indicator", "region", "year", "sex", "value"),
    [
        # 2000년 전 시군구 출생아 수는 1997년부터 있는 시군구 출생 표로
        ("출생아 수", "수원시", 1997, "계", 14377),
        # 인구 10만 명당 사망률은 조사망률(1,000명당)과 다른 지표이고 남녀로 나뉜다
        ("인구 10만 명당 사망률", "전국", 2025, "남", 763.8),
        ("인구 10만 명당 사망률", "전국", 2025, "여", 661.8),
        # 그해 귀화 허가 인원은 법무부 국적 취득 유형별 표의 '귀화' 칸
        ("귀화 허가자 수", "전국", 2025, "계", 11344),
    ],
)
def test_dictionary_sources_reach_loaded_tables(indicator, region, year, sex, value) -> None:
    res = lookup.value(indicators.spec(indicator), region, year, sex)
    assert res["status"] == "ok" and res["value"] == value


@pytest.mark.needs_data
@pytest.mark.parametrize(
    ("tbl", "question", "parsed", "items", "cell"),
    [
        (
            "DT_1IN2010",
            "부산 금정구에서 부부와 결혼 안 한 형제자매가 함께 사는 가구의 85세 이상 인구",
            {"regions": ["부산광역시 금정구"], "ages": [[85, None]]},
            [],
            "1세대가구_부부+미혼형제자매",
        ),
        (
            "DT_1IN1509",
            "울산 남구에서 부부만 사는 가구에 속한 10대 후반 남자 몇 명이야?",
            {"regions": ["울산광역시 남구"], "sex": "남", "ages": [[15, 19]]},
            ["부부만 사는 가구"],
            "1세대가구_부부",
        ),
    ],
)
def test_rule_path_picks_the_household_composition_cell(tbl, question, parsed, items, cell):
    """규칙 경로도 세대구성 표현을 그 이름의 칸 하나로 정한다 ('세대구성별 계'로 두거나 '부부'가
    든 칸을 모두 더하지 않는다)"""
    spec, why = dynamic_indicator.build(
        tbl, question, {"type": "value", **parsed}, None, {"conditions": {"items": items}}
    )
    assert why is None and cell in spec["cells"]


@pytest.mark.needs_data
def test_total_population_before_single_age_table_uses_the_older_total_table() -> None:
    """1세별 표(2008년~)보다 앞선 해의 총인구는 시군구 총인구 표로 답한다. 연령을 물으면 그대로
    범위 밖, 그해에 없던 지역은 그대로 '그해 없던 지역'"""
    assert indicators.value("총인구", "계룡시", 2003)["value"] == 31058
    assert indicators.value("총인구", "인천광역시 남동구", 1992)["value"] == 373025
    series = indicators.trend("총인구", "인천광역시 남동구", 1992, 2002)["series"]
    assert (series[0]["year"], series[-1]["value"]) == (1992, 403574)
    assert indicators.value("총인구", "서울", 2005, ages=[[20, 29]])["status"] == "out_of_range"
    assert indicators.value("총인구", "계룡시", 1990)["status"] == "region_not_in_year"


@pytest.mark.needs_data
def test_age_specific_fertility_reads_the_item_coded_age_cell() -> None:
    """연령이 항목 칸인 표: 물은 연령 구간의 칸 하나로 답한다. 칸 여럿(비율)은 더하지 않고 구간
    불일치, 연령을 말하지 않으면 구간을 말해 달라고 한다"""
    spec = indicators.spec("연령별 출산율")
    assert lookup.value(spec, "전국", 2025, "계", [[30, 34]])["value"] == 73.1
    assert lookup.value(spec, "전국", 2025, "계", [[25, 34]])["status"] == "band_mismatch"
    assert lookup.value(spec, "전국", 2025, "계", None)["status"] == "band_mismatch"
