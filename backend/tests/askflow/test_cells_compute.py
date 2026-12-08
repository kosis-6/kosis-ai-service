"""칸 고르기(이름 → 코드) · 계산 노드 · 그래프 연결 시험 (DB · LLM 없이, 값은 지어낸 것)."""

import asyncio

import pytest

from app.askflow import graph
from app.askflow.exec import catalog, fetch
from app.askflow.exec.catalog import Axis, Code
from app.askflow.exec.frame import Frame, Key
from app.askflow.nodes import cells as cells_node
from app.askflow.nodes import compute as compute_node
from app.askflow.nodes import plan as plan_node

AXES = (
    Axis(0, "항목", False, (Code(1, "인구", "인구", 1),)),
    Axis(
        1,
        "행정구역별",
        True,
        (
            Code(10, "전국", "전국", 1),
            Code(11, "가도", "가도", 1),
            Code(14, "중구", "가도 > 중구", 2),
            Code(15, "중구", "라도 > 중구", 2),
        ),
    ),
    Axis(2, "성별", False, (Code(20, "계", "계", 1), Code(21, "남자", "남자", 1))),
)
VALUE = {"id": "pop", "measure": "인구", "unit_kind": "count", "period": {"kind": "latest"}}


@pytest.fixture
def fake_catalog(monkeypatch):
    monkeypatch.setattr(catalog, "axes", lambda t: AXES)
    monkeypatch.setattr(catalog, "cells_with_values", lambda t, i, d: frozenset())
    monkeypatch.setattr(catalog, "periods", lambda t: {"A": (2024, 2025)})


def test_to_spec_maps_names_paths_and_roles(fake_catalog):
    ans = {
        "item": "인구",
        "axes": {"행정구역별": ["가도", "라도 > 중구"], "성별": ["계"]},
        "roles": {"전국": "total"},
    }
    spec, errs = cells_node.to_spec("T", ans, VALUE)
    assert not errs and spec.axes == {1: [11, 15], 2: [20]} and spec.roles == {10: "total"}


def test_to_spec_rejects_ambiguous_unknown_and_overlap(fake_catalog):
    _, errs = cells_node.to_spec(
        "T", {"item": "인구", "axes": {"행정구역별": ["중구"], "성별": ["계"]}}, VALUE
    )
    assert any("여럿" in e for e in errs)
    _, errs = cells_node.to_spec("T", {"item": "인구", "axes": {"연령": ["계"]}}, VALUE)
    assert any("없음" in e for e in errs)
    _, errs = cells_node.to_spec(
        "T",
        {
            "item": "인구",
            "axes": {"행정구역별": ["가도", "가도 > 중구"], "성별": ["계"]},
            "each": [],
        },
        VALUE,
    )
    assert any("겹침" in e for e in errs)  # 지역을 더하는데 상위 · 하위를 같이


def test_compute_reads_values_runs_steps_and_shows(monkeypatch):
    def fake_fetch(spec, today):
        f = Frame(
            {Key("가도", 2025): 200.0, Key("나도", 2025): 100.0},
            unit="명",
            digits=0,
            source=["T · 인구"],
        )
        return fetch.Fetched(f, type("R", (), {"changed": None, "periods": [2025]})(), "A")

    monkeypatch.setattr(compute_node, "fetch", fake_fetch)
    spec = fetch.CellSpec("T", 1, {1: [11]}, {"kind": "latest"})
    state = {
        "plan": {
            "values": [VALUE],
            "steps": [{"id": "s1", "op": "top_n", "in": ["pop"], "args": {"n": 1}}],
            "output": {"show": [{"from": "s1", "label": "1위"}]},
        },
        "cells": {"found": {"pop": {"spec": spec, "changed": None}}, "missing": []},
    }
    facts = asyncio.run(compute_node.compute(state))["facts"]
    assert facts["shown"][0]["cells"][0]["region"] == "가도"
    assert facts["shown"][0]["cells"][0]["text"] == "200명"
    assert facts["values"]["pop"]["source"] == ["T · 인구"]


@pytest.mark.parametrize("status,want", [("ready", "ok"), ("clarify", "end")])
def test_check_routes_ready_to_cells_and_clarify_to_end(status, want):
    state = {"plan_errors": [], "plan": {"status": status}}
    assert plan_node.next_after_check(state) == want


def test_graph_has_cells_and_compute():
    nodes = set(graph.build().get_graph().nodes)
    assert {"cells", "compute"} <= nodes


def test_level_token_expands_and_item_list(fake_catalog):
    ans = {"item": ["인구"], "axes": {"행정구역별": ["@시군구"], "성별": ["계"]}}
    spec, errs = cells_node.to_spec("T", ans, VALUE)
    assert not errs and spec.axes[1] == [14, 15]  # 시군구 단계 = 경로 깊이 2
    ans = {"item": "인구", "axes": {"행정구역별": ["@시군구:라도"], "성별": ["계"]}}
    spec, _ = cells_node.to_spec("T", ans, VALUE)
    assert spec.axes[1] == [15]
    # 항목 목록은 받는다 (12/07: 항목마다 따로 읽음). 목록에 없는 항목 이름은 알린다
    _, errs = cells_node.to_spec("T", {"item": ["인구", "x"], "axes": {}}, VALUE)
    assert any("'x'" in e for e in errs)


def test_period_gap_marks_nearest_as_tentative(fake_catalog, monkeypatch):
    monkeypatch.setattr(catalog, "periods", lambda t, item=None: {"A": (1970, 1980)})
    spec = fetch.CellSpec("T", 1, {1: [11], 2: [20]}, {"kind": "year", "year": 1965})
    assert "1970" in cells_node.period_gap(spec)
    spec = fetch.CellSpec("T", 1, {1: [11], 2: [20]}, {"kind": "year", "year": 1970})
    assert cells_node.period_gap(spec) is None
    assert cells_node._rank({"tentative": None}) < cells_node._rank({"tentative": "x"})


def test_stale_table_is_tentative_not_dropped(monkeypatch):
    from datetime import date

    from app.askflow.exec.fetch import CellSpec

    spec = CellSpec(table="T", item=1, axes={}, period={"kind": "latest"})
    monkeypatch.setattr(catalog, "periods", lambda t, item=None: {"A": (2010, 2015, 2020)})
    today = date(2026, 12, 5)
    assert cells_node.stale_last_year(spec, today) == 2020  # 잠정 후보 (버리지 않음)
    spec_year = CellSpec(table="T", item=1, axes={}, period={"kind": "year", "year": 2015})
    assert cells_node.stale_last_year(spec_year, today) is None  # 연도를 말하면 해당 없음
    monkeypatch.setattr(catalog, "periods", lambda t, item=None: {"M": (202609,)})
    assert cells_node.stale_last_year(spec, today) is None


def test_generic_tokens_leaf_and_children():
    from app.askflow.exec.catalog import Axis, Code

    ax = Axis(
        1,
        "국적(지역)별",
        False,
        (
            Code(1, "총계", "총계", 1),
            Code(2, "아시아주계", "아시아주계", 1),
            Code(3, "중국", "아시아주계 > 중국", 2),
            Code(4, "베트남", "아시아주계 > 베트남", 2),
            Code(5, "북아메리카주계", "북아메리카주계", 1),
            Code(6, "미국", "북아메리카주계 > 미국", 2),
        ),
    )
    assert cells_node.expand(ax, "@가장아래") == [
        1,
        3,
        4,
        6,
    ]  # 총계는 아래 칸이 없어 포함 (roles 로 거름)
    assert cells_node.expand(ax, "@아래:아시아주계") == [3, 4]


def test_split_needed_and_summed_axes(fake_catalog):
    plan = {
        "steps": [
            {"id": "s1", "op": "top_n", "in": ["v1"]},
            {"id": "s2", "op": "sum", "in": ["v2"]},
        ]
    }
    assert cells_node.split_needed(plan) == {"v1"}
    summed = fetch.CellSpec("T", 1, {1: [14], 2: [20, 21]}, {"kind": "latest"})
    assert cells_node.summed_axes(summed) == ["성별"]  # 성별 두 칸을 더함
    split = fetch.CellSpec("T", 1, {1: [14], 2: [20, 21]}, {"kind": "latest"}, each={1, 2})
    assert cells_node.summed_axes(split) == []
