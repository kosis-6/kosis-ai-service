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
    log = cells.same_table_pairs([("old", "all")], found, seen)
    assert not any(e["table"] for e in log)  # 옮기지 않음 (섞였다는 주의만 남김)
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


# 12/09 ㄱ: 분자 · 분모가 다른 조사의 표에서 와 기준이 섞이던 것 (제주 노인 비율)


def test_split_pairs_asks_both_tables_for_both_values():
    found = {"old": _x("CENSUS"), "all": _x("RESIDENT")}
    seen = {"CENSUS": {"old": _x("CENSUS")}, "RESIDENT": {"all": _x("RESIDENT")}}
    again = cells.split_pairs([("old", "all")], found, seen)
    assert again == {"RESIDENT": [("old", "all")], "CENSUS": [("old", "all")]}
    seen["RESIDENT"]["old"] = _x("RESIDENT")  # 이미 둘 다 물어본 표는 다시 묻지 않음
    assert "RESIDENT" not in cells.split_pairs([("old", "all")], found, seen)


def test_split_pairs_skips_same_table_or_aligned_elsewhere():
    same = {"old": _x("A"), "all": _x("A")}
    assert cells.split_pairs([("old", "all")], same, {"A": dict(same)}) == {}
    found = {"old": _x("A"), "all": _x("B")}
    seen = {"C": {"old": _x("C"), "all": _x("C")}}
    assert cells.split_pairs([("old", "all")], found, seen) == {}


def test_pair_prefers_named_survey_then_denominator_table():
    seen = {
        "CENSUS": {"old": _x("CENSUS"), "all": _x("CENSUS")},
        "RESIDENT": {"old": _x("RESIDENT"), "all": _x("RESIDENT")},
    }
    found = {"old": _x("CENSUS"), "all": _x("CENSUS2")}
    cells.same_table_pairs([("old", "all")], found, seen, ("RESIDENT",))
    assert found["old"]["table"] == found["all"]["table"] == "RESIDENT"
    found = {"old": _x("CENSUS"), "all": _x("RESIDENT")}  # 고른 표가 없으면 분모를 읽은 표
    cells.same_table_pairs([("old", "all")], found, {**seen})
    assert found["old"]["table"] == "RESIDENT"


def test_pair_left_split_leaves_warning():
    found = {"old": _x("CENSUS"), "all": _x("RESIDENT")}
    seen = {"CENSUS": {"old": _x("CENSUS")}, "RESIDENT": {"all": _x("RESIDENT")}}
    log = cells.same_table_pairs([("old", "all")], found, seen)
    assert log and log[0]["notes"][0].startswith("주의: ") and "섞였을 수" in log[0]["notes"][0]


def test_named_survey(monkeypatch):
    names = {"R": "주민등록인구현황", "C": "인구총조사", "P": "장래인구추계"}
    monkeypatch.setattr(cells.tables, "meta", lambda t: {"survey": names[t]})
    seen = {"C": {}, "R": {}, "P": {}}
    assert cells.named_survey("제주 주민등록인구 기준 고령인구 비율", seen) == ["R"]
    assert cells.named_survey("인구총조사 인구 기준 노령화지수", seen) == ["C"]
    assert cells.named_survey("서울 노령화지수", seen) == []
