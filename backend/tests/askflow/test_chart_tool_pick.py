"""make_chart 가 계산한 결과를 표에서 꺼낸 값보다 먼저 그리는지 (12/06 상위 5곳 문제).

계획의 show 순서는 규칙이 없어 상위 N 이 앞에도 뒤에도 올 수 있다.
"""

import pytest

from app.agent import chart_tool

SIDO = ["서울특별시", "부산광역시", "대구광역시", "인천광역시", "광주광역시", "대전광역시"]
WHOLE = [0.58, 0.68, 0.75, 0.76, 0.70, 0.79]
TOP = ["대전광역시", "인천광역시", "대구광역시"]


def _cells(names: list[str], values: list[float]) -> list[dict]:
    return [{"region": n, "period": 2024, "value": v} for n, v in zip(names, values, strict=True)]


@pytest.mark.parametrize("top_first", [True, False])
def test_top_n_drawn_not_whole_lookup(top_first: bool) -> None:
    whole = {
        "from": "v1",
        "label": "시도별",
        "kind": "value",
        "unit": "",
        "cells": _cells(SIDO, WHOLE),
    }
    top = {
        "from": "s1",
        "label": "상위 3곳",
        "kind": "value",
        "unit": "",
        "cells": _cells(TOP, [0.79, 0.76, 0.75]),
    }
    shown = [top, whole] if top_first else [whole, top]
    chart = chart_tool._engine_chart({"shown": shown, "raw": ["v1"]})  # noqa: SLF001
    assert chart is not None
    assert [r["label"] for r in chart["rows"]] == TOP


def test_single_computed_value_falls_back_to_lookup() -> None:
    trend = [
        {"region": "전국", "period": y, "value": v} for y, v in [(2020, 1), (2021, 2), (2022, 3)]
    ]
    change = [{"region": "전국", "period": 2022, "value": 200.0}]
    stored = {
        "shown": [
            {"from": "chg", "label": "증감률", "kind": "value", "unit": "%", "cells": change},
            {"from": "v1", "label": "추이", "kind": "value", "unit": "명", "cells": trend},
        ],
        "raw": ["v1"],
    }
    chart = chart_tool._engine_chart(stored)  # noqa: SLF001
    assert chart is not None
    assert chart["type"] == "line"
    assert len(chart["rows"]) == 3


@pytest.mark.parametrize("view", ["bar", "table"])
def test_asked_view_is_applied(view: str) -> None:
    trend = [
        {"region": "양천구", "period": y, "value": v}
        for y, v in [(2021, 447302), (2022, 440000), (2023, 435000), (2024, 430976)]
    ]
    results = {
        "r1": {
            "label": "양천구 인구",
            "shown": [
                {"from": "v1", "label": "추이", "kind": "value", "unit": "명", "cells": trend}
            ],
            "raw": ["v1"],
        }
    }
    shown, observation = chart_tool.make_chart({"sources": ["r1"], "view": view}, results)
    assert observation["problems"] == []
    assert [c["view"] for c in shown] == [view]
