"""통합판 (12/07 세진): ① 지역마다 따로 낸 연도별 값을 한 그래프에 · ② 앞 턴 결과를 차트 · 계산으로
다시 쓰면 답 쓰기 · 출처에 넣기 · ③ 조회 없이 앞 대화 값으로 답한 이어 묻기는 ok"""

import asyncio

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


def test_overlapping_regions_do_not_replace_the_primary_series():
    births = _series("v1", "서울", [39_456, 40_000, 41_000], unit="명")
    births["cells"] += _series("v1", "부산", [13_000, 14_000, 15_000])["cells"]
    deaths = _series("v2", "서울", [50_000, 51_000, 52_000], unit="명")
    deaths["label"] = "서울 사망자 수"

    chart = chart_tool._engine_chart({"shown": [births, deaths], "raw": ["v1", "v2"]})  # noqa: SLF001

    assert chart["series"] == ["서울", "부산"]
    assert chart["rows"][1]["values"] == [40_000, 14_000]


def test_common_title():
    assert chart_tool._common_title(["마포구 출생아 수", "용산구 출생아 수"]) == "출생아 수"  # noqa: SLF001
    assert chart_tool._common_title(["출생아", "혼인 건수"]) == "출생아 · 혼인 건수"  # noqa: SLF001


def _state() -> dict:
    old = {"id": "S6", "tool": "query_statistics", "sources": ["「출생」 (A)"], "results": []}
    now = {"id": "S8", "tool": "query_statistics", "sources": ["「혼인」 (B)"], "results": []}
    return {"results": {"S6": {"obs": old}, "S8": {"obs": now}, "S2": {"obs": None}}}


def test_reused_earlier_results_by_chart_or_combine():
    state = _state()
    obs = [
        {"id": "S8", "tool": "query_statistics"},
        {"id": "G9", "tool": "make_chart", "used_sources": ["S6", "S8", "S2"]},
    ]
    got = integrated._reused(obs, state)  # noqa: SLF001
    assert [o["id"] for o in got] == ["S6"]  # 이번 턴 조회(S8) · 관찰 없는 결과는 빼고
    comb = [{"id": "C9", "tool": "combine", "calculation": {"inputs": {"S6#3": {}, "C5": {}}}}]
    assert [o["id"] for o in integrated._reused(comb, state)] == ["S6"]  # noqa: SLF001
    failed = [{"id": "G9", "tool": "make_chart", "sources": ["S6"], "error": "x"}]
    assert integrated._reused(failed, state) == []  # noqa: SLF001


def test_only_plotted_chart_sources_are_reused():
    state = _state() | {"drawn": []}
    state["results"]["S6"]["shown"] = [_summary("v1", "마포구")]
    state["results"]["S8"]["shown"] = [_series("v2", "용산구", [1, 2, 3])]

    async def draw(sources):
        call = {"tool": "make_chart", "sources": sources}
        observation, _ = await integrated._run_tool(call, "G9", state)
        return observation

    failed = asyncio.run(draw(["S6"]))
    assert failed["problems"] and not failed["charts"]
    assert integrated._reused([failed], state) == []  # noqa: SLF001
    partial = asyncio.run(draw(["S6", "S8"]))
    assert partial["problems"] and partial["charts"]
    assert partial["used_sources"] == ["S8"]
    assert [o["id"] for o in integrated._reused([partial], state)] == ["S8"]  # noqa: SLF001


def _route(relation: str) -> router.Route:
    return router.Route("numeric", relation, "jev", {})


def test_history_sources_are_selected_only_for_followups_without_tools():
    done = {"action": "done", "reuse_sources": ["S6", "S99", 1]}
    followup = _route("followup")
    selected = integrated._history_sources(followup, done, [])
    assert selected == ["S6", "S99"]
    assert [o["id"] for o in integrated._reused([], _state(), selected)] == ["S6"]  # noqa: SLF001
    assert integrated._history_sources(_route("new"), done, []) == []  # noqa: SLF001
    assert integrated._history_sources(followup, done, [{"tool": "query_statistics"}]) == []  # noqa: SLF001
    assert integrated._history_sources(followup, done | {"action": "ask"}, []) == []  # noqa: SLF001


def test_history_answer_requires_a_validated_result_reference(monkeypatch):
    drafts = iter(["원문에 적힌 42.9% 외에는 확인할 값이 없습니다.", "- [[S6#1]]"])

    async def write(_):
        return next(drafts), "test"

    monkeypatch.setattr(integrated, "_write", write)
    state = _state()
    state["results"]["S6"]["obs"]["results"] = [
        {"label": "감소율", "cells": [{"ref": "S6#1", "where": "마포구", "text": "42.9%"}]}
    ]
    reused = integrated._reused([], state, ["S6"])  # noqa: SLF001
    question = "42.9%가 맞아?"

    answer, _, checks = asyncio.run(integrated._write_checked(question, []))
    assert "42.9%" in answer
    assert not integrated._from_history(checks, reused)  # noqa: SLF001

    answer, _, checks = asyncio.run(integrated._write_checked(question, reused))
    assert "감소율 · 마포구: 42.9%" in answer
    assert integrated._from_history(checks, reused)  # noqa: SLF001
    assert not integrated._from_history(checks, [])  # noqa: SLF001
