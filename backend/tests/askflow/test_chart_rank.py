"""그래프는 순위 숫자 대신 순위의 입력 값을 순위 순서로
(12/07: 아파트 가구 비율 순위에서 17위 제주가 맨 위 막대로 보임)"""

from app.agent import chart_tool

RATIO = {"세종": 79.4, "광주": 68.8, "서울": 44.8, "제주": 25.8}


def _cells(values: dict[str, float]) -> list[dict]:
    return [{"region": r, "period": 2025, "label": "", "value": v} for r, v in values.items()]


def _shown(with_ratio: bool = True) -> list[dict]:
    ranks = {"제주": 4.0, "서울": 3.0, "광주": 2.0, "세종": 1.0}
    rank = {"from": "s2", "label": "순위", "kind": "number", "unit": "위", "cells": _cells(ranks)}
    ratio = {
        "from": "s1",
        "label": "아파트가구비율",
        "kind": "ratio",
        "unit": "%",
        "cells": _cells(dict(sorted(RATIO.items(), key=lambda kv: kv[0]))),
    }
    return [rank, ratio] if with_ratio else [rank]


STEPS = [
    {"id": "s1", "op": "ratio", "in": ["apt", "all"]},
    {"id": "s2", "op": "rank", "in": ["s1"]},
]


def test_rank_inputs():
    assert chart_tool.rank_inputs(STEPS) == {"s2": "s1"}
    assert chart_tool.rank_inputs(None) == {}


def test_rank_drawn_as_input_values_in_rank_order():
    stored = {"shown": _shown(), "raw": ["apt", "all"], "ranks": {"s2": "s1"}}
    chart = chart_tool._engine_chart(stored)  # noqa: SLF001
    assert chart["unit"] == "%"
    assert [r["label"] for r in chart["rows"]] == ["세종", "광주", "서울", "제주"]
    assert [r["value"] for r in chart["rows"]] == [79.4, 68.8, 44.8, 25.8]


def test_cells_left_out_of_rank_are_left_out_of_chart():
    shown = _shown()
    shown[1]["cells"].append({"region": "읍부", "period": 2025, "label": "", "value": 54.5})
    stored = {"shown": shown, "raw": [], "ranks": {"s2": "s1"}}
    chart = chart_tool._engine_chart(stored)  # noqa: SLF001
    assert [r["label"] for r in chart["rows"]] == ["세종", "광주", "서울", "제주"]


def test_rank_without_input_is_not_drawn():
    stored = {"shown": _shown(with_ratio=False), "raw": [], "ranks": {"s2": "s1"}}
    assert chart_tool._engine_chart(stored) is None  # noqa: SLF001


def test_no_rank_unchanged():
    shown = [_shown()[1]]
    assert chart_tool._ranked_as_inputs(shown, {}) is shown  # noqa: SLF001
