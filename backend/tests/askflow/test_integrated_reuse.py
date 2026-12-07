"""통합판 (12/07 세진): ① 지역마다 따로 낸 연도별 값을 한 그래프에 · ② 앞 턴 결과를 차트 · 계산으로
다시 쓰면 답 쓰기 · 출처에 넣기 · ③ 조회 없이 앞 대화 값으로 답한 이어 묻기는 ok"""

from app.agent import chart_tool, integrated, router

YEARS = [2023, 2024, 2025]


def _series(fr: str, region: str, values: list[float], unit: str = "") -> dict:
    cells = [
        {"region": region, "period": y, "value": v, "text": f"{v:,.0f}"}
        for y, v in zip(YEARS, values, strict=True)
    ]
    return {
        "from": fr,
        "label": f"{region} 출생아 수",
        "kind": "count",
        "unit": unit,
        "cells": cells,
    }


def _summary(fr: str, region: str) -> dict:
    cell = {"region": region, "period": 2025, "value": -10.0, "text": "-10.0%"}
    return {
        "from": fr,
        "label": f"{region} 추이 요약",
        "kind": "ratio",
        "unit": "",
        "cells": [cell],
    }


def test_regions_split_values_drawn_together():
    shown = [
        _summary("s1", "마포구"),
        _summary("s2", "용산구"),
        _series("v1", "마포구", [1571, 1721, 1936]),
        _series("v2", "용산구", [1012, 1045, 1130]),
    ]
    chart = chart_tool._engine_chart({"shown": shown, "raw": ["v1", "v2"]})  # noqa: SLF001
    assert chart["type"] == "line" and chart["series"] == ["마포구", "용산구"]
    assert chart["rows"][-1]["values"] == [1936, 1130]
    assert chart["title"] == "출생아 수"


def test_other_unit_or_single_value_not_joined():
    shown = [_series("v1", "마포구", [1, 2, 3]), _series("v2", "용산구", [4, 5, 6], unit="건")]
    chart = chart_tool._engine_chart({"shown": shown, "raw": ["v1", "v2"]})  # noqa: SLF001
    assert chart["series"] is None and [r["value"] for r in chart["rows"]] == [1, 2, 3]
    one = chart_tool._engine_chart({"shown": [_series("v1", "마포구", [1, 2, 3])], "raw": ["v1"]})  # noqa: SLF001
    assert one["series"] is None


def test_common_title():
    assert chart_tool._common_title(["마포구 출생아 수", "용산구 출생아 수"]) == "출생아 수"  # noqa: SLF001
    assert chart_tool._common_title(["출생아", "혼인 건수"]) == "출생아 · 혼인 건수"  # noqa: SLF001


def _state() -> dict:
    old = {"id": "S6", "tool": "query_statistics", "sources": ["「출생」 (A)"], "results": []}
    now = {"id": "S8", "tool": "query_statistics", "sources": ["「혼인」 (B)"], "results": []}
    return {
        "results": {
            "S6": {"obs": old, "table_sources": [{"tbl_id": "A"}]},
            "S8": {"obs": now, "table_sources": [{"tbl_id": "B"}]},
        }
    }


def test_reused_earlier_results_by_chart_or_combine():
    state = _state()
    obs = [
        {"id": "S8", "tool": "query_statistics"},
        {"id": "G9", "tool": "make_chart", "sources": ["S6", "S8"]},
    ]
    got = integrated._reused(obs, state)  # noqa: SLF001
    assert [r["obs"]["id"] for r in got] == ["S6"]  # 이번 턴 조회(S8)는 빼고
    comb = [{"id": "C9", "tool": "combine", "inputs": ["S6#3", "C5"]}]
    assert [r["obs"]["id"] for r in integrated._reused(comb, state)] == ["S6"]  # noqa: SLF001
    failed = [{"id": "G9", "tool": "make_chart", "sources": ["S6"], "error": "x"}]
    assert integrated._reused(failed, state) == []  # noqa: SLF001


def _route(relation: str) -> router.Route:
    return router.Route("numeric", relation, "jev", {})


def test_answer_from_history_is_ok_only_when_it_holds():
    done = {"action": "done"}
    yes = integrated._from_history(_route("followup"), done, [], "마포구가 -42.9%로 더 큽니다")  # noqa: SLF001
    assert yes and integrated._status("numeric", [], [], yes) == "ok"  # noqa: SLF001
    assert not integrated._from_history(_route("new"), done, [], "-42.9%")  # noqa: SLF001
    assert not integrated._from_history(_route("followup"), {"action": "ask"}, [], "1")  # noqa: SLF001
    fb = [{"unsupported_numbers": ["1"], "fallback": True}]
    assert not integrated._from_history(_route("followup"), done, fb, "1")  # noqa: SLF001
    assert not integrated._from_history(_route("followup"), done, [], "찾지 못했습니다")  # noqa: SLF001
    assert not integrated._from_history(_route("followup"), done, [], "2025년 값은 없습니다")  # noqa: SLF001
    assert integrated._status("numeric", [], [], False) == "failed"  # noqa: SLF001
