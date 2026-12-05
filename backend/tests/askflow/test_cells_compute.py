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


def test_stale_table_for_latest(monkeypatch):
    from datetime import date

    monkeypatch.setattr(catalog, "periods", lambda t: {"A": (2009, 2010, 2011)})
    today = date(2026, 12, 5)
    assert "2011" in cells_node.stale("T", {"kind": "latest"}, today)
    assert (
        cells_node.stale("T", {"kind": "year", "year": 2010}, today) is None
    )  # 연도를 말하면 괜찮음
    monkeypatch.setattr(catalog, "periods", lambda t: {"M": (202609,)})
    assert cells_node.stale("T", [{"kind": "latest"}], today) is None
