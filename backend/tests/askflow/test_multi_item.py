"""항목 축의 칸 여럿을 따로 읽기
(12/07: 종교별 · 이혼 사유별 · 교통수단별 순위가 '1위' 하나로 나옴 — 항목을 하나만 읽었다)"""

from app.askflow.exec import catalog, fetch, ops_rank
from app.askflow.exec.catalog import Axis, Code
from app.askflow.exec.fetch import CellSpec, Fetched
from app.askflow.exec.frame import Frame, Key
from app.askflow.nodes import cells
from app.askflow.plan.period import Resolved

RELIGION = {10: "불교", 11: "개신교", 12: "천주교", 13: "종교없음", 19: "계"}
AXES = (
    Axis(0, "항목", False, tuple(Code(k, n, n, 1) for k, n in RELIGION.items())),
    Axis(1, "행정구역", True, (Code(1, "전국", "전국", 1),)),
)
VALUES = {10: 5184182.0, 11: 8439316.0, 12: 3304002.0, 13: 32193347.0}


def _one(spec: CellSpec, today=None) -> Fetched:
    frame = Frame({Key("전국", 2025, ""): VALUES[spec.item]}, kind="count", unit="명", source=["T"])
    return Fetched(frame, Resolved("year", [2025]), "A")


def test_items_read_one_by_one_and_ranked(monkeypatch):
    monkeypatch.setattr(catalog, "axes", lambda t: AXES)
    monkeypatch.setattr(fetch, "_fetch_latest", _one)
    spec = CellSpec("T", 10, {1: [1]}, {"kind": "latest"}, items=(10, 11, 12, 13))
    got = fetch.fetch(spec)
    labels = {k.label: v for k, v in got.frame.cells.items()}
    assert labels == {
        "불교": 5184182.0,
        "개신교": 8439316.0,
        "천주교": 3304002.0,
        "종교없음": 32193347.0,
    }
    ranked = ops_rank.rank([got.frame], {})
    first = min(ranked.cells, key=lambda k: ranked.cells[k])
    assert first.label == "종교없음" and ranked.cells[first] == 1.0


def test_items_with_other_unit_left_out(monkeypatch):
    monkeypatch.setattr(catalog, "axes", lambda t: AXES)

    def mixed(spec, today=None):
        got = _one(spec)
        if spec.item == 12:
            got.frame.unit = "%"
        return got

    monkeypatch.setattr(fetch, "_fetch_latest", mixed)
    got = fetch.fetch(CellSpec("T", 10, {1: [1]}, {"kind": "latest"}, items=(10, 12)))
    assert [k.label for k in got.frame.cells] == ["불교"]
    assert any("단위" in m for m in got.frame.missing)


def test_single_item_path_unchanged(monkeypatch):
    calls = []
    monkeypatch.setattr(fetch, "_fetch_latest", lambda s, t=None: calls.append(s) or _one(s))
    fetch.fetch(CellSpec("T", 10, {1: [1]}, {"kind": "latest"}))
    assert len(calls) == 1 and calls[0].items == ()


def test_to_spec_accepts_item_list(monkeypatch):
    monkeypatch.setattr(catalog, "axes", lambda t: AXES)
    monkeypatch.setattr(cells, "check", lambda spec: [])
    ans = {"item": ["불교", "개신교", "천주교"], "axes": {"행정구역": ["전국"]}}
    spec, errors = cells.to_spec("T", ans, {"period": {"kind": "latest"}})
    assert errors == [] and spec.item == 10 and spec.items == (10, 11, 12)
    one, _ = cells.to_spec("T", {"item": ["불교"], "axes": {"행정구역": ["전국"]}}, {})
    assert one.item == 10 and one.items == ()
