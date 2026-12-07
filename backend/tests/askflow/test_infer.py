"""통계 검정 · 예측 연산 (ops_infer, 12/06 실험). scipy 가 없으면 건너뛴다."""

import math

import pytest

from app.askflow.exec import ops_infer as I
from app.askflow.exec.frame import Frame, Key

stats = pytest.importorskip("scipy.stats")


def series(vals: dict[int, float], region: str = "전국", unit: str = "명") -> Frame:
    return Frame({Key(region, y, ""): v for y, v in vals.items()}, kind="count", unit=unit)


def regions(vals: dict[str, float], year: int = 2024, kind: str = "ratio") -> Frame:
    return Frame({Key(r, year, ""): v for r, v in vals.items()}, kind=kind, unit="%")


def test_trend_test_matches_scipy():
    y = {2010 + i: 100 + 3 * i + (1 if i % 2 else -1) for i in range(12)}
    out = I.OPS["trend_test"]([series(y)], {})
    (k,) = out.cells
    lr = stats.linregress(list(y), list(y.values()))
    assert out.cells[k] == pytest.approx(lr.pvalue)
    assert k.period == 2021
    assert "기각" in out.text[k] and "증가 추세" in out.text[k]
    assert out.meta["series"][0]["slope"] == pytest.approx(lr.slope)
    assert out.meta["p"] == pytest.approx(lr.pvalue) and "기울기" in out.meta["how"]


def test_trend_test_needs_five_points():
    out = I.OPS["trend_test"]([series({2020: 1, 2021: 2, 2022: 3})], {})
    assert out.cells == {Key(): None}
    assert "5개 이상" in out.missing[-1]


def test_trend_flat_not_rejected():
    y = {2010 + i: 100 + (5 if i % 2 else -5) for i in range(10)}
    out = I.OPS["trend_test"]([series(y)], {})
    (k,) = out.cells
    assert out.cells[k] > 0.05 and "채택" in out.text[k]


def test_group_test_two_groups_welch_and_mw():
    a = regions({"서울": 10.0, "인천": 11.0, "경기": 12.0, "세종": 10.5})
    b = regions({"부산": 20.0, "대구": 21.0, "광주": 19.5, "전남": 22.0, "경북": 21.5})
    out = I.OPS["group_test"]([a, b], {"names": ["수도권", "그 밖"]})
    wt = stats.ttest_ind(list(a.cells.values()), list(b.cells.values()), equal_var=False)
    assert out.meta["result"]["p_welch"] == pytest.approx(wt.pvalue)
    assert out.meta["groups"][0]["name"] == "수도권"
    assert out.cells[Key()] < 0.05
    assert out.meta["result"]["hedges_g"] < 0


def test_group_test_drops_total_cells():
    a = regions({"전국": 50.0, "서울": 10.0, "인천": 11.0, "경기": 12.0})
    a.roles = {"전국": "total"}
    b = regions({"부산": 20.0, "대구": 21.0, "광주": 19.5})
    out = I.OPS["group_test"]([a, b], {})
    assert out.meta["groups"][0]["n"] == 3


def test_group_test_three_groups_anova():
    g = [regions({f"r{i}{j}": 10 * i + j for j in range(4)}) for i in range(3)]
    out = I.OPS["group_test"](g, {})
    assert out.meta["result"]["p_anova"] == pytest.approx(
        stats.f_oneway(*[list(x.cells.values()) for x in g]).pvalue
    )


def test_group_test_paired():
    a = series({2015 + i: 100 + i * 2 for i in range(8)}, region="서울")
    b = series({2015 + i: 90 + i * 2 + (0.5 if i % 2 else 0) for i in range(8)}, region="부산")
    # 짝: 연도끼리 (지역 이름은 달라도 연도 축으로 맞춘다)
    a2 = Frame({Key("", k.period, ""): v for k, v in a.cells.items()}, kind="count", unit="명")
    b2 = Frame({Key("", k.period, ""): v for k, v in b.cells.items()}, kind="count", unit="명")
    out = I.OPS["group_test"]([a2, b2], {"paired": True, "names": ["서울", "부산"]})
    assert out.meta["test"] == "paired"
    assert len(out.meta["pairs"]) == 8
    assert out.meta["mean_diff"] == pytest.approx(9.75)


def test_normality():
    v = {f"r{i}": x for i, x in enumerate([1, 2, 2, 3, 3, 3, 4, 4, 5, 30])}
    out = I.OPS["normality"]([regions(v)], {})
    assert out.cells[Key()] == pytest.approx(stats.shapiro(list(v.values())).pvalue)
    assert "기각" in out.text[Key()]


def test_correlation_test():
    x = regions({f"r{i}": float(i) for i in range(10)})
    y = regions({f"r{i}": 2.0 * i + (1 if i % 3 else 0) for i in range(10)})
    out = I.OPS["correlation_test"]([x, y], {})
    pr = stats.pearsonr(list(x.cells.values()), list(y.cells.values()))
    assert out.meta["r"] == pytest.approx(pr.statistic)
    assert out.cells[Key()] == pytest.approx(pr.pvalue)
    assert any("원인" in c for c in out.meta["caveats"])


def test_chi_square_two_inputs():
    m = Frame({Key("", 2020, "미혼"): 300.0, Key("", 2020, "유배우"): 500.0,
               Key("", 2020, "사별"): 50.0}, kind="count", unit="명")  # fmt: skip
    f = Frame({Key("", 2020, "미혼"): 250.0, Key("", 2020, "유배우"): 480.0,
               Key("", 2020, "사별"): 150.0}, kind="count", unit="명")  # fmt: skip
    out = I.OPS["chi_square"]([m, f], {"names": ["남자", "여자"]})
    res = stats.chi2_contingency([[300, 500, 50], [250, 480, 150]])
    assert out.cells[Key()] == pytest.approx(res.pvalue)
    assert out.meta["rows"] == ["남자", "여자"]
    assert 0 < out.meta["cramers_v"] < 1


def test_chi_square_one_input_two_axes():
    rows = [("서울", "남", 10), ("서울", "여", 20), ("부산", "남", 30), ("부산", "여", 25)]
    cells = {Key(r, 2020, s): float(n) for r, s, n in rows}
    out = I.OPS["chi_square"]([Frame(cells, kind="count", unit="명")], {})
    assert out.meta["dof"] == 1


def test_structural_break():
    y = {2010 + i: 100 + i for i in range(6)} | {2016 + i: 106 - 3 * i for i in range(6)}
    out = I.OPS["structural_break"]([series(y)], {"at": 2016})
    (k,) = out.cells
    assert out.cells[k] < 0.05
    s = out.meta["series"][0]
    assert s["slope_before"] == pytest.approx(1.0)
    assert s["slope_after"] == pytest.approx(-3.0)


def test_forecast_linear_series():
    y = {2010 + i: 1000 + 20 * i + (3 if i % 2 else -3) for i in range(15)}
    out = I.OPS["forecast"]([series(y)], {"to_year": 2030})
    years = sorted(k.period for k in out.cells)
    assert years == list(range(2025, 2031))
    k = Key("전국", 2030, "")
    assert out.cells[k] == pytest.approx(1000 + 20 * 20, rel=0.02)
    s = out.meta["series"][0]
    lo, hi = s["forecast"][-1][2], s["forecast"][-1][3]
    assert lo < out.cells[k] < hi
    # 멀수록 넓어지는 구간
    first = s["forecast"][0]
    assert (hi - lo) > (first[3] - first[2])
    assert "공식 추계가 아니라" in out.meta["caveats"][0]
    assert out.kind == "count" and out.unit == "명"


def test_forecast_exponential_prefers_log_or_holt():
    y = {2005 + i: 100 * 1.08**i for i in range(18)}
    out = I.OPS["forecast"]([series(y)], {"ahead": 3})
    s = out.meta["series"][0]
    assert s["model"] in ("log_linear", "holt")
    assert out.cells[Key("전국", 2025, "")] == pytest.approx(100 * 1.08**20, rel=0.03)


def test_forecast_refuses_far_or_short():
    short = series({2020: 1, 2021: 2, 2022: 3})
    assert I.OPS["forecast"]([short], {"ahead": 2}).cells == {Key(): None}
    long = series({2015 + i: float(i) for i in range(8)})
    out = I.OPS["forecast"]([long], {"to_year": 2060})
    assert "너무 멀어" in out.missing[-1]


def test_forecast_monthly_refused():
    m = series({202401 + i: float(i) for i in range(10)})
    assert "연 자료만" in I.OPS["forecast"]([m], {"ahead": 1}).missing[-1]


def test_forecast_census_gaps():
    y = {1990 + 5 * i: 1000 + 50 * i for i in range(7)}  # 5년마다
    out = I.OPS["forecast"]([series(y)], {"to_year": 2025})
    assert not math.isnan(out.cells[Key("전국", 2025, "")])
    assert out.meta["series"][0]["model"] != "holt"


def test_validate_forecast_args():
    from datetime import date

    from app.askflow.plan import validate as V

    plan = {
        "restated": "x", "shape": "value", "status": "ready", "clarify": None,
        "assumptions": [],
        "values": [{"id": "a", "measure": "인구", "unit_kind": "count", "region": "all",
                    "period": {"kind": "all"}}],
        "steps": [{"id": "f", "op": "slope", "in": ["a"], "args": {}}],
        "output": {"show": [{"from": "f", "label": "x"}]},
    }  # fmt: skip
    step = {"id": "f", "op": "forecast", "in": ["a"], "args": {"to_year": 2031}}
    errs = V._step_year_errors(step, 0, {2030}, date(2026, 12, 6))
    assert any("to_year" in e for e in errs)
    assert not V._step_year_errors(
        {**step, "args": {"to_year": 2030}}, 0, {2030}, date(2026, 12, 6)
    )
    assert not V.validate(plan, "인구", date(2026, 12, 6))


def test_sig_no_exponent():
    assert I._sig(-15312.4) == "-15,300"
    assert I._sig(0.012345) == "0.0123"
    assert "e" not in I._sig(1.53e7)


def test_forecast_flags_recent_jump():
    y = {2006 + i: 300.0 - 6 * i + (1 if i % 2 else -1) for i in range(18)}
    y[2024], y[2025] = 260.0, 290.0  # 줄던 값이 마지막 두 해에 크게 뛴다
    out = I.OPS["forecast"]([series(y)], {"ahead": 2})
    assert out.meta["series"][0]["last_off_trend"]
    assert any("크게 벗어나" in c for c in out.meta["caveats"])


def test_foreign_check_allows_fact_words_and_math_signs():
    from app.askflow.nodes import answer_guard as g

    facts = "t 검정 p 0.001 미만, 헤지스 g 0.98"
    assert g.foreign_problem("p값은 {1}, 헤지스 g는 {2}입니다", facts) is None
    assert g.foreign_problem("고령인구 ÷ 총인구 × 100") is None
    assert g.foreign_problem("increase 했습니다", facts)


def test_forecast_tries_holt_on_yearly_series():
    pytest.importorskip("statsmodels")
    y = {2006 + i: 330000.0 - 5000 * i for i in range(20)}
    out = I.OPS["forecast"]([series(y)], {"ahead": 2})
    assert "holt" in out.meta["series"][0]["backtest"]


def test_chi_square_drops_empty_column_and_reports_shape():
    m = Frame({Key("", 2020, "미혼"): 300.0, Key("", 2020, "유배우"): 500.0,
               Key("", 2020, "미상"): None}, kind="count", unit="명")  # fmt: skip
    f = Frame({Key("", 2020, "미혼"): 250.0, Key("", 2020, "유배우"): 480.0,
               Key("", 2020, "미상"): None}, kind="count", unit="명")  # fmt: skip
    out = I.OPS["chi_square"]([m, f], {})
    assert out.meta["dropped"] == ["미상"]
    one = Frame({Key("", 2020, "미혼"): 300.0}, kind="count", unit="명")
    bad = I.OPS["chi_square"]([one, one], {})
    assert "2×1" in bad.missing[-1]


def test_stat_viz_draws_every_kind():
    from app.askflow import stat_viz

    y = {2010 + i: 100 + 3 * i + (1 if i % 2 else -1) for i in range(12)}
    metas = [
        I.OPS["trend_test"]([series(y)], {}).meta,
        I.OPS["forecast"]([series(y)], {"ahead": 3}).meta,
        I.OPS["structural_break"]([series(y)], {"at": 2016}).meta,
        I.OPS["group_test"](
            [regions({"a": 1.0, "b": 2.0, "c": 3.0}), regions({"d": 5.0, "e": 6.0, "f": 7.5})],
            {"names": ["가", "나"]},
        ).meta,
        I.OPS["correlation_test"](
            [
                regions({f"r{i}": float(i) for i in range(6)}),
                regions({f"r{i}": i * 2.0 + (i % 2) for i in range(6)}),
            ],
            {},  # fmt: skip
        ).meta,
        I.OPS["normality"]([regions({f"r{i}": float(i * i) for i in range(8)})], {}).meta,
    ]
    for m in metas:
        s = stat_viz.svg(m)
        assert s and s.startswith("<svg") and s.endswith("</svg>"), m["viz"]
    shown = [{"from": "t", "meta": metas[0]}, {"from": "v", "cells": []}]
    got = stat_viz.analyses(shown)
    assert len(got) == 1 and got[0]["svg"]


def test_rate_test_two_regions():
    ev = Frame({Key("서울", 2024, ""): 40000.0, Key("부산", 2024, ""): 20000.0},
               kind="count", unit="명")  # fmt: skip
    pop = Frame({Key("서울", 2024, ""): 9_400_000.0, Key("부산", 2024, ""): 3_300_000.0},
                kind="count", unit="명")  # fmt: skip
    out = I.OPS["rate_test"]([ev, pop], {})
    rr = out.meta["result"]["rate_ratio"]
    first, second = (g["name"] for g in out.meta["groups"])  # 가나다순: 부산, 서울
    assert (first, second) == ("부산", "서울")
    assert rr == pytest.approx((20000 / 3_300_000) / (40000 / 9_400_000))
    assert out.cells[Key()] < 0.001
    lo, hi = out.meta["result"]["rr_ci"]
    assert lo < rr < hi


def test_rate_test_three_regions_homogeneous():
    ev = Frame({Key(r, 2024, ""): 100.0 for r in "abc"}, kind="count", unit="명")
    pop = Frame({Key(r, 2024, ""): 10000.0 for r in "abc"}, kind="count", unit="명")
    out = I.OPS["rate_test"]([ev, pop], {})
    assert out.cells[Key()] == pytest.approx(1.0)


def test_cells_near_names_for_missing_cell():
    """칸 이름을 못 찾으면 이름이 비슷한 실제 칸을 이유에 붙인다 (고르기는 LLM, 12/06)"""
    from app.askflow.exec.catalog import Axis, Code
    from app.askflow.nodes import cells

    long = "중위 추계(기본 추계: 출산율-중위 / 기대수명-중위)"
    ax = Axis(
        1, "시나리오별", False, (Code(1, long, long, 1), Code(2, "고위 추계", "고위 추계", 1))
    )
    assert cells._near(ax, "중위 추계") == [long]
    assert cells._near(ax, "저위") == []


# ── 분포 모양 (distribution_fit, 12/07) ──


def ages(counts: dict[str, float], region: str = "서울특별시") -> Frame:
    return Frame({Key(region, 2025, k): v for k, v in counts.items()}, kind="count", unit="명")


def _normal_counts(mean: float, sd: float, n: float, top: int = 100) -> dict[str, float]:
    out = {}
    for a in range(top + 1):
        lo = stats.norm.cdf((a - mean) / sd) if a else 0.0
        hi = stats.norm.cdf((a + 1 - mean) / sd) if a < top else 1.0
        out[f"{a}세" if a < top else f"{a}세 이상"] = n * (hi - lo)
    return out


def test_bin_labels():
    assert I._bin("0세") == (0, 1, "one")
    assert I._bin("15~19세") == (15, 20, "range")
    assert I._bin("5 - 9세") == (5, 10, "range")
    assert I._bin("100세 이상") == (100, None, "open")
    assert I._bin("85세이상") == (85, None, "open")
    assert I._bin("계") is None


def test_distribution_fit_bell_shape_overlaps():
    out = I.OPS["distribution_fit"]([ages(_normal_counts(42, 15, 9_000_000))], {})
    m = out.meta
    assert m["test"] == "distribution_fit"
    assert m["mean"] == pytest.approx(42, abs=0.1)
    assert m["sd"] == pytest.approx(15, abs=0.3)
    assert m["overlap"] > 0.99 and m["w"] < 0.05
    assert any("매우 커서" in c for c in m["caveats"])
    assert len(m["bins"]) == 101 and any("끝이 열린" in n for n in m["notes"])


def test_distribution_fit_flat_shape_is_far_from_normal():
    flat = {f"{a}세": 100_000.0 for a in range(80)}
    m = I.OPS["distribution_fit"]([ages(flat)], {}).meta
    assert m["kurtosis"] < -1 and m["w"] > 0.1 and m["overlap"] < 0.95
    assert m["p"] < 0.001


def test_distribution_fit_keeps_one_width_and_skips_totals():
    five = {f"{a}~{a + 4}세": 1000.0 + a for a in range(0, 80, 5)}
    mixed = {**five, "15~64세": 99_999.0, "계": 1e6, "0세": 5.0, "1세": 6.0}
    m = I.OPS["distribution_fit"]([ages(mixed)], {}).meta
    assert [b[1] - b[0] for b in m["bins"]] == [5] * 16
    assert any("구간이 아닌 칸" in n for n in m["notes"])
    assert any("너비가 다른" in n for n in m["notes"])


def test_distribution_fit_needs_ordered_bins():
    out = I.OPS["distribution_fit"]([ages({"평균 초과": 1.0, "평균 이하": 2.0})], {})
    assert out.cells[Key()] is None and out.missing


def test_distribution_fit_svg():
    from app.askflow import stat_viz

    m = I.OPS["distribution_fit"]([ages(_normal_counts(42, 15, 9_000_000))], {}).meta
    s = stat_viz.svg(m)
    assert s and s.count("<rect") > 100 and "정규분포 곡선" in s


def test_distribution_fit_peaks():
    one = I.OPS["distribution_fit"]([ages(_normal_counts(42, 15, 9_000_000))], {}).meta
    assert one["peaks"] == [pytest.approx(42, abs=2)]
    a, b = _normal_counts(30, 6, 4_000_000), _normal_counts(55, 7, 4_000_000)
    two = I.OPS["distribution_fit"]([ages({k: a[k] + b[k] for k in a})], {}).meta
    assert [round(x / 5) * 5 for x in two["peaks"]] == [30, 55]
    assert "봉우리 2개" in two["how"]


def test_slope_compare_births_fall_faster_than_deaths_rise():
    births = series({2015 + i: 83_000 - 3_700 * i + (300 if i % 2 else -300) for i in range(11)})
    deaths = series({2015 + i: 43_000 + 950 * i + (200 if i % 3 else -200) for i in range(11)})
    out = I.OPS["slope_compare"]([births, deaths], {"names": ["출생아 수", "사망자 수"]})
    m = out.meta
    assert m["test"] == "slope_compare"
    assert m["series"][0]["slope"] == pytest.approx(-3700, rel=0.02)
    assert m["series"][1]["slope"] == pytest.approx(950, rel=0.05)
    assert m["p"] < 0.001 and "출생아 수 쪽이 약 3.9배" in m["how"]


def test_slope_compare_needs_five_common_points():
    a = series({2021 + i: 10.0 + i for i in range(5)})
    b = series({2023 + i: 5.0 + i for i in range(5)})
    out = I.OPS["slope_compare"]([a, b], {})
    assert out.cells[Key()] is None and "5개 이상" in out.missing[-1]


def test_slope_compare_svg():
    from app.askflow import stat_viz

    a = series({2015 + i: 100.0 - 3 * i for i in range(8)})
    b = series({2015 + i: 50.0 + i for i in range(8)})
    s = stat_viz.svg(I.OPS["slope_compare"]([a, b], {"names": ["가", "나"]}).meta)
    assert s and "기울기" in s


def test_rows_for_report_tables():
    from app.askflow import stat_viz

    m = I.OPS["distribution_fit"]([ages(_normal_counts(42, 15, 9_000_000))], {}).meta
    r = {row[0]: row for row in stat_viz.rows(m)}
    assert r["귀무가설 (H0)"][1] == m["h0"] and "대립가설 (H1)" in r and "겹침" in "".join(r)
    assert r["정규분포와 겹침"][1].endswith("%") and all(len(x) == 3 for x in r.values())
    fc = I.OPS["forecast"](
        [series({2010 + i: 100.0 + 5 * i for i in range(12)})], {"ahead": 2}
    ).meta
    fr = stat_viz.rows(fc)
    assert any("예측" in x[0] and "실제 값이 아니라" in x[2] for x in fr)
    for meta in (
        I.OPS["trend_test"]([series({2015 + i: 100.0 - 3 * i for i in range(8)})], {}).meta,
        I.OPS["normality"]([regions({f"r{i}": float(i * i) for i in range(8)})], {}).meta,
    ):
        assert stat_viz.rows(meta) and all(len(x) == 3 for x in stat_viz.rows(meta))


def test_correlation_refuses_single_value_and_constant():
    births = series({2016 + i: 75_000.0 - 3_000 * i for i in range(10)}, region="서울특별시")
    one = Frame({Key("서울특별시", 2025, ""): -490_440.0}, kind="count", unit="명")
    out = I.OPS["correlation_test"]([births, one], {})
    assert out.cells[Key()] is None and "하나뿐" in out.missing[-1]
    flat = series({2016 + i: 5.0 for i in range(10)}, region="서울특별시")
    out = I.OPS["correlation_test"]([births, flat], {})
    assert out.cells[Key()] is None and "모두 같아" in out.missing[-1]


def test_correlation_over_time_warns_spurious():
    a = series({2016 + i: 100.0 - 3 * i + (i % 2) for i in range(10)}, region="서울특별시")
    b = series({2016 + i: 50.0 - i + (i % 3) for i in range(10)}, region="서울특별시")
    m = I.OPS["correlation_test"]([a, b], {}).meta
    assert any("허위 상관" in c for c in m["caveats"])


def test_validate_rejects_single_change_into_test():
    from app.askflow.plan import validate as V

    made_by = {"s1": "change"}
    step = {"id": "s2", "op": "correlation_test", "in": ["births", "s1"], "args": {}}
    errs = V._single_into_test_errors(step, 1, made_by)
    assert errs and "yoy_change" in errs[0]
    assert not V._single_into_test_errors({**step, "in": ["births", "y"]}, 1, {"y": "yoy_change"})
