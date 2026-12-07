"""비율의 분자 · 분모 (12/07 세진): 가 한 표에서 읽기 · 나 시점이 다르면 비율을 내지 않기"""

from app.askflow.exec import ops_arith
from app.askflow.exec.frame import Frame, Key
from app.askflow.nodes import cells

PLAN = {
    "values": [{"id": "old"}, {"id": "all"}],
    "steps": [{"id": "s1", "op": "ratio", "in": ["old", "all"], "args": {"scale": 100}}],
}


def _x(table, tentative=False, changed=None):
    return {"table": table, "tentative": tentative, "changed": changed}


def test_ratio_pairs_and_partners():
    assert cells.ratio_pairs(PLAN) == [("old", "all")]
    assert cells.partners([("old", "all")], "all") == ["old"]
    step_input = {"values": [{"id": "a"}], "steps": [{"op": "ratio", "in": ["a", "s0"]}]}
    assert cells.ratio_pairs(step_input) == []  # 단계 결과가 든 짝은 표로 맞출 수 없음


def test_pair_moves_to_table_with_both():
    found = {"old": _x("A"), "all": _x("B")}
    seen = {"A": {"old": _x("A")}, "B": {"all": _x("B")}, "C": {"old": _x("C"), "all": _x("C")}}
    log = cells.same_table_pairs([("old", "all")], found, seen)
    assert found["old"]["table"] == found["all"]["table"] == "C" and log[0]["table"] == "C"


def test_pair_not_moved_to_worse_period_or_when_already_same():
    found = {"old": _x("A"), "all": _x("B", tentative=True)}  # 지금 짝도 임시여도 옮기지 않음
    seen = {"C": {"old": _x("C", tentative=True), "all": _x("C", tentative=True)}}
    assert cells.same_table_pairs([("old", "all")], found, seen) == []
    assert found["old"]["table"] == "A"
    same = {"old": _x("A"), "all": _x("A")}
    assert cells.same_table_pairs([("old", "all")], same, {"C": dict(same)}) == []


def _f(period, value):
    return Frame({Key("전라남도", period): value}, kind="count", unit="명")


def test_ratio_refuses_different_years():
    out = ops_arith.ratio([_f(2025, 485330.0), _f(2010, 1728749.0)], {"scale": 100})
    assert all(v is None for v in out.cells.values())
    assert any("시점이 달라" in m for m in out.missing)


def test_ratio_same_year_or_month_of_same_year_ok():
    out = ops_arith.ratio([_f(2025, 485330.0), _f(2025, 1778545.0)], {"scale": 100})
    assert round(next(iter(out.cells.values())), 1) == 27.3
    out = ops_arith.ratio([_f(2025, 1.0), _f(202511, 4.0)], {"scale": 100})
    assert next(iter(out.cells.values())) == 25.0
