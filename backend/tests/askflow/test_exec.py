"""계산 실행 단위 시험: 손으로 계산한 값과 대조 (평가 문항 문장은 넣지 않음, 값은 지어낸 것)."""

from datetime import date

import pytest

from app.askflow.exec import units
from app.askflow.exec.frame import Frame, Key
from app.askflow.exec.run import IMPL, run_steps
from app.askflow.plan.ops import OPS

TODAY = date(2026, 12, 5)


def F(cells: dict, **kw) -> Frame:
    return Frame({Key(*k) if isinstance(k, tuple) else Key(k): v for k, v in cells.items()}, **kw)


def run1(op, ins, **args):
    return IMPL[op](ins, args)


def test_every_planned_op_has_an_implementation():
    assert set(OPS) == set(IMPL)


def test_ratio_pairs_by_region_and_broadcasts_single():
    foreign = F({("A", 2025): 10, ("B", 2025): 30})
    pop = F({("A", 2025): 200, ("B", 2025): 300})
    r = run1("ratio", [foreign, pop], scale=100)
    assert r.cells == {Key("A", 2025): 5.0, Key("B", 2025): 10.0} and r.unit == "%"
    national = F({("전국", 2025): 1000})
    share = run1("ratio", [pop, national], scale=100)  # 한쪽이 하나 → 모든 칸에
    assert share.cells[Key("B", 2025)] == 30.0


def test_pairs_on_varying_axis_and_missing_partner():
    a = F({("A", 2024): 1, ("A", 2025): 2, ("C", 2025): 9})
    b = F({("A", 2020): 10, ("B", 2020): 20})  # 지역만 달라짐 → 지역끼리
    r = run1("divide", [a, b])
    assert r.cells[Key("A", 2025)] == 0.2 and r.cells[Key("C", 2025)] is None
    assert any("C" in m for m in r.missing)


def test_divide_by_zero_is_missing_not_error():
    r = run1("divide", [F({"A": 1, "B": 2}), F({"A": 0, "B": 4})])
    assert r.cells[Key("A")] is None and r.cells[Key("B")] == 0.5 and r.missing


def test_change_is_later_minus_earlier_both_forms():
    s = F({("A", 2020): 100, ("A", 2025): 80, ("B", 2020): 50, ("B", 2025): 60})
    c = run1("change", [s], **{"from": 2020, "to": 2025})
    assert c.cells == {Key("A", 2025): -20, Key("B", 2025): 10}
    old, new = F({"A": 100}), F({"A": 120})
    assert run1("change", [old, new]).cells[Key("A")] == 20  # [이전, 나중]
    assert run1("pct_change", [old, new]).cells[Key("A")] == pytest.approx(20.0)


def test_pp_change_and_diff_units():
    r = F({("A", 2020): 4.0, ("A", 2025): 5.5}, kind="ratio", unit="%")
    assert run1("pp_change", [r]).cells[Key("A", 2025)] == pytest.approx(1.5)
    assert (
        run1(
            "diff", [F({"A": 5.5}, kind="ratio", unit="%"), F({"A": 4}, kind="ratio", unit="%")]
        ).unit
        == "%p"
    )
    assert run1("diff", [F({"A": 120}, kind="index"), F({"A": 100}, kind="index")]).unit == "포인트"


def test_cagr_uses_real_years():
    s = F({("A", 2015): 100, ("A", 2025): 200})
    assert run1("cagr", [s]).cells[Key("A", 2025)] == pytest.approx((2**0.1 - 1) * 100)


def test_scale_factor():
    assert run1("scale", [F({"A": 1086.9}, kind="index")], factor=0.01).cells[
        Key("A")
    ] == pytest.approx(10.869)


def test_sum_skips_total_and_reports_missing():
    f = F({"전국": 100, "A": 40, "B": 60, "C": None}, roles={"전국": "total"})
    s = run1("sum", [f])
    assert s.values() == [100] and any("1개" in m for m in s.missing)


def test_weighted_mean_and_plain_mean():
    rate = F({"A": 10.0, "B": 20.0}, kind="ratio")
    w = F({"A": 1, "B": 3})
    assert run1("mean", [rate], weights=w).values() == [pytest.approx(17.5)]
    assert run1("mean", [rate]).values() == [15.0]


def test_grouped_median_needs_explicit_bounds():
    counts = F({("", 0, "0-9"): 10, ("", 0, "10-19"): 30, ("", 0, "20-29"): 10})
    m = run1("median", [counts], grouped=[[0, 10], [10, 20], [20, 30]])
    assert m.values() == [pytest.approx(15.0)]  # 25번째: 10 + (25-10)/30*10


def test_top_n_ties_exclude_and_total_role():
    f = F(
        {"전국": 999, "A": 5, "B": 9, "C": 9, "D": 7, "기타": 50},
        roles={"전국": "total", "기타": "other"},
    )
    t = run1("top_n", [f], n=1)
    assert set(t.cells) == {Key("B"), Key("C")}  # 공동 1위 둘 다, 전국 · 기타 빠짐
    t2 = run1("top_n", [f], n=2, exclude=["C"])
    assert set(t2.cells) == {Key("B"), Key("D")}
    assert run1("rank", [f]).cells[Key("D")] == 3.0  # 1, 1, 3
    assert set(run1("bottom_n", [f], n=1).cells) == {Key("A")}


def test_rank_by_group_per_region():
    f = F({("A", 2025, "x"): 1, ("A", 2025, "y"): 5, ("B", 2025, "x"): 9, ("B", 2025, "y"): 2})
    t = run1("top_n", [f], n=1, by="region")
    assert set(t.cells) == {Key("A", 2025, "y"), Key("B", 2025, "x")}


def test_filter_against_other_value_and_every_period():
    regions = F({"A": 32.0, "B": 30.5, "C": 33.1})
    national = F({"전국": 31.6})
    keep = run1("filter", [regions], conditions=[{"gt": national}])
    assert set(keep.cells) == {Key("A"), Key("C")}
    s = F({("A", 2020): 140, ("A", 2025): 160, ("B", 2020): 160, ("B", 2025): 170})
    both = run1("filter", [s], conditions=[{"ge": 150}], every_period=True)
    assert {k.region for k in both.cells} == {"B"}


def test_intersect_union_pick():
    a, b = F({"A": 1, "B": 2, "C": 3}), F({"B": 0, "C": 0, "D": 0})
    assert {k.region for k in run1("intersect", [a, b]).cells} == {"B", "C"}
    assert {k.region for k in run1("union", [a, b]).cells} == {"A", "B", "C", "D"}
    assert {k.region for k in run1("pick", [a, F({"C": 1})]).cells} == {"C"}


def test_trend_ops():
    s = F({("A", 2021): 10, ("A", 2022): 12, ("A", 2023): 13, ("A", 2024): 11, ("A", 2025): 15})
    t = run1("trend_summary", [s])
    assert t.cells[Key("A", 2025)] == 5 and "2021" in t.text[Key("A", 2025)]
    assert run1("direction", [s]).text[Key("A", 2025)] == "증가"
    st = run1("streak", [s])
    assert st.cells[Key("A", 2025)] == 2.0 and st.text[Key("A", 2025)] == "2021~2023"
    assert run1("peaks", [s]).text[Key("A", 2025)] == "2025"
    assert run1("cumulative", [s]).cells[Key("A", 2025)] == 61
    assert run1("index", [s], base=2021).cells[Key("A", 2025)] == pytest.approx(150.0)
    assert run1("moving_average", [s], window=2).cells[Key("A", 2022)] == 11.0
    assert run1("slope", [F({("A", 2020): 0, ("A", 2022): 4})]).cells[Key("A", 2022)] == 2.0


def test_crossover():
    a = F({("A", 2020): 1, ("A", 2021): 3, ("A", 2022): 5})
    b = F({("A", 2020): 2, ("A", 2021): 2, ("A", 2022): 2})
    assert run1("crossover", [a, b]).text == {Key("A", 2021): "2021"}


def test_judge_ops():
    assert run1("yes_no", [F({"A": 5})], condition={"gt": 3}).text[Key("A")] == "예"
    c = run1(
        "classify",
        [F({"A": 6.5, "B": 15, "C": 25})],
        thresholds=[7, 14, 20],
        labels=["가", "나", "다", "라"],
    )
    assert [c.text[Key(x)] for x in "ABC"] == ["가", "다", "라"]  # 6.5<7 · 14≤15<20 · 25≥20
    p = run1(
        "compare_pairs_direction",
        [F({"A": 3, "B": 1, "C": 2}), F({"A": 1, "B": 2, "C": 2})],
        pair_on=["region"],
    )
    assert p.values() == [1.0] and "작은 짝 1" in p.text[Key()]
    r = run1("correlation", [F({"A": 1, "B": 2, "C": 3}), F({"A": 2, "B": 4, "C": 6})])
    assert r.values() == [pytest.approx(1.0)]


def test_run_steps_resolves_period_specs_and_refs():
    pop = F(
        {
            ("A", 2015): 100,
            ("A", 2020): 110,
            ("A", 2025): 130,
            ("B", 2015): 100,
            ("B", 2020): 90,
            ("B", 2025): 95,
        }
    )
    nat = F({("전국", 2025): 112.5})
    steps = [
        {
            "id": "s1",
            "op": "change",
            "in": ["pop"],
            "args": {"from": {"kind": "years_ago", "n": 10}, "to": {"kind": "latest"}},
        },
        {"id": "s2", "op": "filter", "in": ["pop"], "args": {"conditions": [{"gt": "nat"}]}},
        {"id": "s3", "op": "nope", "in": ["pop"]},
    ]
    env, log = run_steps({"pop": pop, "nat": nat}, steps, TODAY)
    assert env["s1"].cells == {Key("A", 2025): 30, Key("B", 2025): -5}
    assert {k.region for k in env["s2"].cells} == {"A"}
    assert env["s3"].missing and len(log) == 3


def test_units_and_rounding():
    assert units.to_base("천명") == (1000.0, "명") and units.to_base("명") == (1.0, "명")
    assert units.show(12.345, "ratio", "%") == "12.3%"
    assert units.show(1234567, "count", "명") == "1,234,567명"
    assert units.show(2.0, "number", "배") == "2.00배"
    assert units.show(0.799, "ratio", "", source_digits=3) == "0.799"
    assert units.show(1 / 3, "ratio", "%", user=4) == "0.3333%"
    assert units.show(None, "count", "명") == "못 냄"


def test_ties_survive_float_noise():
    a = F({"A": 34.03, "B": 33.92, "C": 33.5})
    b = F({"A": 31.32, "B": 31.21, "C": 31.0})
    gap = run1("subtract", [a, b])  # 2.71 · 2.71(부동소수 끝 다름) · 2.5
    assert set(run1("argmax", [gap]).cells) == {Key("A"), Key("B")}


def test_add_single_values_names_every_place():
    """값 하나씩 더하면 결과 칸 이름에 더한 지역을 모두 적는다 (12/06)"""
    a = Frame({Key("강남구", 2025, ""): 1.0}, kind="count", unit="명")
    b = Frame({Key("서초구", 2025, ""): 2.0}, kind="count", unit="명")
    c = Frame({Key("송파구", 2025, ""): 3.0}, kind="count", unit="명")
    out = IMPL["add"]([a, b, c], {})
    assert out.cells == {Key("강남구 + 서초구 + 송파구", 2025, ""): 6.0}
    d = Frame({Key("강남구", 2024, ""): 1.0}, kind="count", unit="명")
    mixed = IMPL["add"]([a, d], {})
    assert list(mixed.cells) == [Key("강남구", 2025, "")]  # 시점이 다르면 시점은 첫 값 그대로


def test_scale_by_power_of_ten_moves_digits():
    """천명당 4.9 × 0.1 = 100명당 0.49 (12/07: 종류 기본 자릿수로 0.5 가 되던 것)"""
    a = Frame({Key("서울", 2024, ""): 4.9}, kind="ratio", unit="천명당", digits=1)
    out = IMPL["scale"]([a], {"factor": 0.1, "unit": "100명당"})
    assert out.digits == 2
    (v,) = out.cells.values()
    assert units.show(v, out.kind, out.unit, out.digits) == "100명당 0.49"
    no_digits = Frame({Key(): 12.0}, kind="ratio", unit="%")
    assert IMPL["scale"]([no_digits], {"factor": 0.01}).digits == 3  # 비율 기본 1 + 2
    assert IMPL["scale"]([a], {"factor": 100}).digits == 0
    assert IMPL["scale"]([a], {"factor": 0.5}).digits is None  # 10의 거듭제곱이 아니면 종류 규칙


def test_per_units_go_before_the_value():
    assert units.show(4.9, "ratio", "천명당", 1) == "천명당 4.9"
    assert units.show(5.2, "ratio", "10,000당") == "10,000당 5.2"
    assert units.show(19.3, "ratio", "%") == "19.3%"
    assert units.show(1200.0, "count", "명") == "1,200명"


def test_change_records_compared_span():
    """증감 결과에 비교한 두 시점을 남긴다 (12/07: 5년 증감을 '전년 대비'로 씀)"""
    a = Frame({Key("춘천시", y, ""): v for y, v in [(2021, 100.0), (2024, 90.0), (2025, 80.0)]},
              kind="count", unit="명")  # fmt: skip
    out = IMPL["change"]([a], {})
    assert out.meta == {"compare": [[2021, 2025]]}
    old = Frame({Key("춘천시", 2024, ""): 90.0}, kind="count", unit="명")
    new = Frame({Key("춘천시", 2025, ""): 80.0}, kind="count", unit="명")
    assert IMPL["change"]([old, new], {}).meta == {"compare": [[2024, 2025]]}
    from app.askflow.nodes.answer import _span_text

    assert _span_text([[2021, 2025]]) == " (비교한 두 시점: 2021년 → 2025년, 4년 사이)"


def test_years_between_annual_and_month_endpoint():
    """연간 값 뒤에 올해 최신 달을 붙인 줄: 2021(12월로 봄) → 2026년 11월 = 4년 11개월"""
    from app.askflow.exec.ops_arith import _years

    assert _years(2021, 202611) == pytest.approx(4 + 11 / 12)
    a = Frame({Key("원주시", 2021, ""): 100.0, Key("원주시", 202611, ""): 90.0},
              kind="count", unit="명")  # fmt: skip
    (text,) = IMPL["trend_summary"]([a], {}).text.values()
    assert text.startswith("2021년 100명 → 2026년 11월 90명") and "연평균 -2.1%" in text


def test_yoy_change_makes_a_series():
    """해마다 직전 시점 대비 증감 (12/07: change 는 처음 → 끝 값 하나)"""
    a = Frame({Key("서울", y, ""): v for y, v in ((2020, 100.0), (2021, 90.0), (2022, 95.0))},
              kind="count", unit="명")  # fmt: skip
    out = IMPL["yoy_change"]([a], {})
    assert out.cells == {Key("서울", 2021, ""): -10.0, Key("서울", 2022, ""): 5.0}
    pct = IMPL["yoy_change"]([a], {"pct": True})
    assert pct.unit == "%" and pct.cells[Key("서울", 2021, "")] == pytest.approx(-10.0)
