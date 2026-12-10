"""12/09: 같은 조회에서 따로 나온 형제 결과를 한 그래프로 (고은성님 '왜 10대만 그렸어').

값은 엔진 결과 그대로 옮기기만 한다 (더하거나 새로 계산하지 않는다)."""

from app.agent import chart_tool


def _res(fr, label, cells, kind="count", unit="명", **extra):
    return {"from": fr, "label": label, "kind": kind, "unit": unit, "cells": cells, **extra}


def _c(value, label=None, region="", period=202611):
    return {"region": region, "period": period, "label": label, "value": value, "text": str(value)}


def test_decade_results_become_pyramid():
    shown = [
        _res(f"a{d}", f"{d}대 (남자·여자)", [_c(100 + d, "남자"), _c(200 + d, "여자")])
        for d in (10, 20, 30)
    ]
    chart = chart_tool._engine_chart({"shown": shown, "raw": [x["from"] for x in shown]})  # noqa: SLF001
    assert chart["type"] == "pyramid"
    assert [r["label"] for r in chart["rows"]] == ["10대", "20대", "30대"]
    assert chart["rows"][0]["values"] == [110, 210] and chart["series"] == ["남자", "여자"]


def test_single_age_labels_split_and_sorted():
    cells = [
        _c(v, f"{a}세 · {s}인구수") for a, v in ((19, 5), (2, 7), (10, 9)) for s in ("여자", "남자")
    ]
    chart = chart_tool._engine_chart({"shown": [_res("x", "나이별", cells)], "raw": ["x"]})  # noqa: SLF001
    assert chart["type"] == "pyramid"
    assert [r["label"] for r in chart["rows"]] == ["2세", "10세", "19세"]


def test_region_single_values_become_bar():
    shown = [
        _res(r, f"{r} 합계출산율", [_c(v, region=r, period=2024)], kind="ratio", unit="")
        for r, v in (("서울특별시", 0.58), ("부산광역시", 0.68), ("대구광역시", 0.75))
    ]
    chart = chart_tool._engine_chart({"shown": shown, "raw": [x["from"] for x in shown]})  # noqa: SLF001
    assert chart["type"] == "bar" and [r["label"] for r in chart["rows"]][0] == "대구광역시"


def test_region_by_decade_group():
    shown = [
        _res(f"{r}{d}", f"{r} {d}대 인구", [_c(v, region=r)])
        for r, base in (("서울특별시", 1000), ("부산광역시", 300))
        for d, v in ((20, base), (30, base + 1), (40, base + 2))
    ]
    chart = chart_tool._engine_chart({"shown": shown, "raw": [x["from"] for x in shown]})  # noqa: SLF001
    assert chart["type"] == "group"
    assert len(chart["rows"]) * len(chart["series"]) == 6


def test_month_bars_in_time_order():
    cells = [_c(v, "출생아 수", "서울특별시", 202500 + m) for m, v in ((1, 5), (2, 9), (3, 1))]
    chart = chart_tool._engine_chart({"shown": [_res("b", "월별", cells)], "raw": ["b"]})  # noqa: SLF001
    assert [r["label"] for r in chart["rows"]] == ["2025년 1월", "2025년 2월", "2025년 3월"]


def test_test_results_not_drawn_as_zero_bars():
    ages = [_c(v, f"{a}세", period=2025) for a, v in ((0, 3), (1, 4), (2, 5))]
    shown = [
        _res("busan", "부산 연령별 인구", ages),
        _res("daegu", "대구 연령별 인구", ages),
        _res(
            "s1", "부산 정규성 검정", [_c(0.0, period=None)], kind="number", unit="", meta={"p": 0}
        ),
        _res(
            "s2", "대구 정규성 검정", [_c(0.0, period=None)], kind="number", unit="", meta={"p": 0}
        ),
    ]
    chart = chart_tool._engine_chart({"shown": shown, "raw": ["busan", "daegu"]})  # noqa: SLF001
    assert chart["type"] == "group" and len(chart["rows"]) == 3


def test_top_n_not_merged_with_all_regions():
    regions = [f"지역{i}" for i in range(8)]
    top = _res(
        "s2",
        "상위 3곳",
        [_c(9 - i, region=r) for i, r in enumerate(regions[:3])],
        kind="ratio",
        unit="%",
    )
    every = _res(
        "s1", "전체", [_c(9 - i, region=r) for i, r in enumerate(regions)], kind="ratio", unit="%"
    )
    chart = chart_tool._engine_chart({"shown": [top, every], "raw": []})  # noqa: SLF001
    assert len(chart["rows"]) == 3


def test_turn_values_pooled_into_one_bar():
    results = {
        f"S{i}": {
            "shown": [_res("pop", f"{r} 인구", [_c(v, region=r)])],
            "raw": ["pop"],
            "label": r,
        }
        for i, (r, v) in enumerate((("서울특별시", 9), ("부산광역시", 3), ("대구광역시", 2)), 1)
    }
    charts, got = chart_tool.make_chart({"sources": list(results)}, results)
    assert len(charts) == 1 and len(charts[0]["rows"]) == 3 and not got["problems"]


def test_projection_point_joins_trend_line():
    trend = [_c(v, region="서울특별시", period=y) for y, v in ((2023, 0.55), (2024, 0.58))]
    results = {
        "S1": {
            "shown": [_res("t", "추이", trend, kind="ratio", unit="")],
            "raw": ["t"],
            "label": "추이",
        },
        "S2": {
            "shown": [
                _res(
                    "p",
                    "2030년 추계",
                    [_c(0.61, region="서울특별시", period=2030)],
                    kind="ratio",
                    unit="",
                )
            ],
            "raw": ["p"],
            "label": "추계",
        },
    }
    charts, _ = chart_tool.make_chart({"sources": ["S1", "S2"]}, results)
    assert len(charts) == 1 and [r["label"] for r in charts[0]["rows"]][-1] == "2030"
    assert len(charts[0]["series"]) == 2


def test_age_band_bars_in_age_order():
    cells = [_c(v, f"{a} - {a + 4}세", "부산광역시") for a, v in ((65, 9), (0, 3), (10, 5), (5, 4))]
    chart = chart_tool._engine_chart({"shown": [_res("p", "연령대별 인구", cells)], "raw": ["p"]})  # noqa: SLF001
    assert [r["label"] for r in chart["rows"]] == ["0 - 4세", "5 - 9세", "10 - 14세", "65 - 69세"]


def test_single_turn_value_joins_other_turn_regions():
    """'서울 인구' → '부산이랑 대구도' → '셋 다 막대로' (12/09 C10: 서울이 빠져 조회 담당이 두 번 다시 조회)"""
    results = {
        "S2": {"shown": [_res("pop", "서울 인구", [_c(9, region="서울특별시")])], "raw": ["pop"]},
        "S4": {
            "shown": [
                _res(
                    "pop",
                    "부산 · 대구 인구",
                    [_c(3, region="부산광역시"), _c(2, region="대구광역시")],
                )
            ],
            "raw": ["pop"],
        },
    }
    charts, got = chart_tool.make_chart({"sources": ["S2", "S4"]}, results)
    assert len(charts) == 1 and not got["problems"]
    assert [r["label"] for r in charts[0]["rows"]] == ["서울특별시", "부산광역시", "대구광역시"]


def test_union_refused_when_periods_differ():
    results = {
        "S2": {
            "shown": [_res("pop", "서울 인구", [_c(9, region="서울특별시", period=2024)])],
            "raw": ["pop"],
        },
        "S4": {
            "shown": [
                _res(
                    "pop",
                    "부산 · 대구 인구",
                    [_c(3, region="부산광역시"), _c(2, region="대구광역시")],
                )
            ],
            "raw": ["pop"],
        },
    }
    charts, got = chart_tool.make_chart({"sources": ["S2", "S4"]}, results)
    assert (
        len(charts[0]["rows"]) == 2 and got["problems"]
    )  # 시점이 달라 합치지 않음 (지금처럼 이유)


def test_union_keeps_sibling_regions_inside_one_turn():
    """S4 가 부산 · 대구를 결과 둘로 따로 냈을 때도 셋 다 (12/10: 대구가 빠짐)"""
    results = {
        "S2": {"shown": [_res("pop", "서울 인구", [_c(9, region="서울특별시")])], "raw": ["pop"]},
        "S4": {
            "shown": [
                _res("busan", "부산 인구", [_c(3, region="부산광역시")]),
                _res("daegu", "대구 인구", [_c(2, region="대구광역시")]),
            ],
            "raw": ["busan", "daegu"],
        },
    }
    charts, got = chart_tool.make_chart({"sources": ["S2", "S4"]}, results)
    assert [r["label"] for r in charts[0]["rows"]] == ["서울특별시", "부산광역시", "대구광역시"]
