import asyncio

import pytest

from app.services.calculation import plan_exec as pe
from app.services.calculation.plan_exec import PlanError, Table

DATA = {
    0: {
        "전국": {"2019": 30.0, "2024": 36.0},
        "서울": {"2019": 32.0, "2024": 40.0},
        "부산": {"2019": 28.0, "2024": 35.0},
        "대구": {"2019": 30.0, "2024": 33.0},
        "인천": {"2019": 25.0, "2024": 26.0},
    },
    1: {
        "전국": {"2019": 5.0, "2024": 6.0},
        "서울": {"2019": 5.0, "2024": 7.0},
        "부산": {"2019": 6.0, "2024": 6.5},
        "대구": {"2019": 4.0, "2024": 4.2},
        "인천": {"2019": 5.5, "2024": 5.0},
    },
}


async def fake_get(ind: int, regions, years: list[str], sex=None) -> Table:
    src = DATA[ind]
    regs = list(src) if regions == "all" else [r for r in regions if r in src]
    all_years = sorted({y for r in src.values() for y in r})

    def year(expr: str) -> str:
        if expr == "latest":
            return all_years[-1]
        if expr.startswith("latest-"):
            return str(int(all_years[-1]) - int(expr.split("-")[1]))
        return expr

    ys = [year(y) for y in years]
    rows = {r: {y: src[r].get(y) for y in ys} for r in regs}
    return Table(rows, indicator=f"지표{ind}", unit="%")


def _run(plan):
    trace = {}
    out, all_ = asyncio.run(pe.run(plan, fake_get, trace))
    return out, all_, trace


def test_change_then_rank_then_get_from_step_then_change() -> None:
    plan = {
        "indicators": [{}, {}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["2019", "latest"]},
            {"op": "change", "of": 0, "from": "2019", "to": "latest", "how": "diff"},
            {"op": "rank", "of": 1, "top": 2},
            {"op": "get", "indicator": 1, "regions": {"from_step": 2}, "years": ["2019", "2024"]},
            {"op": "change", "of": 3, "from": "2019", "to": "2024"},
        ],
        "answer": {"step": 4},
    }
    out, all_, trace = _run(plan)
    assert all_[2].order == ["서울", "부산"] and all_[2].meta["total_regions"] == 4
    assert out.rows == {"서울": {"2019→2024": 2.0}, "부산": {"2019→2024": 0.5}}
    assert [s["status"] for s in trace["plan_exec"]] == ["ok"] * 5


def test_combine_diff_and_which_larger() -> None:
    plan = {
        "indicators": [{}, {}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": ["서울", "인천"], "years": ["2024"]},
            {"op": "get", "indicator": 1, "regions": ["서울", "인천"], "years": ["2024"]},
            {"op": "combine", "a": 0, "b": 1, "how": "which_larger"},
            {"op": "combine", "a": 0, "b": 1, "how": "ratio", "scale": 100},
        ],
        "answer": {"step": 2},
    }
    out, all_, _ = _run(plan)
    assert out.rows == {"서울": {"2024": 33.0}, "인천": {"2024": 21.0}}
    assert out.meta["larger"] == {"서울": "a", "인천": "a"}
    assert all_[3].rows["인천"]["2024"] == pytest.approx(520.0) and all_[3].unit == "%"


def test_filter_above_nation_then_filter_top_pct_on_other_indicator() -> None:
    plan = {
        "indicators": [{}, {}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
            {"op": "filter", "of": 0, "cond": {"above": "전국"}},
            {"op": "get", "indicator": 1, "regions": {"from_step": 1}, "years": ["latest"]},
            {"op": "filter", "of": 2, "cond": {"top_pct": 50}},
        ],
    }
    out, all_, _ = _run(plan)
    assert all_[1].order == ["서울"]
    assert out.order == ["서울"] and out.meta["cond"] == {"top_pct": 50}


def test_filter_ge_and_rate_change_and_bottom_rank() -> None:
    plan = {
        "indicators": [{}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["latest-5", "latest"]},
            {"op": "change", "of": 0, "from": "latest-5", "to": "latest", "how": "rate"},
            {"op": "filter", "of": 1, "cond": {"ge": 10}},
            {"op": "rank", "of": 1, "top": 1, "ascending": True},
        ],
        "answer": {"step": 2, "with": [3]},
    }
    out, all_, _ = _run(plan)
    assert all_[1].unit == "%" and all_[1].rows["서울"]["2019→2024"] == pytest.approx(25.0)
    assert out.order == ["서울", "부산", "대구"]
    assert all_[3].order == ["인천"]


def test_pick_keeps_only_regions_from_an_earlier_step() -> None:
    plan = {
        "indicators": [{}, {}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
            {"op": "rank", "of": 0, "top_pct": 50},
            {"op": "get", "indicator": 1, "regions": "all", "years": ["latest"]},
            {"op": "pick", "of": 2, "regions": {"from_step": 1}},
        ],
    }
    out, _, _ = _run(plan)
    assert out.order == ["서울", "부산"] and set(out.rows) == {"서울", "부산"}


def test_validation_catches_bad_plans() -> None:
    assert pe.validate([], 1) == ["steps 가 비어 있음"]
    bad = [
        {"op": "change", "of": 0, "from": "2019", "to": "2024"},
        {"op": "get", "indicator": 3, "regions": "all", "years": []},
        {"op": "sort", "of": 0},
        {"op": "rank", "of": 1},
        {"op": "filter", "of": 1, "cond": {"between": 1}},
    ]
    problems = pe.validate(bad, 2)
    assert any("앞 step" in p for p in problems)
    assert any("indicator 번호 3" in p for p in problems) and any("years" in p for p in problems)
    assert any("모르는 연산" in p for p in problems)
    assert any("top 또는 top_pct" in p for p in problems)
    assert any("filter.cond" in p for p in problems)
    too_many = [{"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]}] * 5
    assert any("get 이 5개" in p for p in pe.validate(too_many, 1))


def test_run_reports_the_failing_step() -> None:
    plan = {
        "indicators": [{}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": ["없는곳"], "years": ["latest"]},
            {"op": "rank", "of": 0, "top": 1},
        ],
    }
    trace = {}
    with pytest.raises(PlanError) as e:
        asyncio.run(pe.run(plan, fake_get, trace))
    assert e.value.step == 0 and e.value.code == "missing_data"
    assert trace["plan_exec"][-1]["status"] == "missing_data"

    plan2 = {
        "indicators": [{}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["2019", "2024"]},
            {"op": "change", "of": 0, "from": "2010", "to": "2024"},
        ],
    }
    with pytest.raises(PlanError) as e2:
        asyncio.run(pe.run(plan2, fake_get))
    assert e2.value.step == 1 and e2.value.code == "out_of_range"


def test_run_passes_the_get_step_sex_to_the_getter() -> None:
    seen: list[str | None] = []

    async def get(ind, regions, years, sex=None):
        seen.append(sex)
        v = {"남": 33.0, "여": 31.0}.get(sex, 0.0)
        seoul = v + 1 if sex == "남" else v
        return Table({"서울": {"2025": seoul}, "부산": {"2025": v}}, unit="세", label=f"{sex}")

    plan = {
        "indicators": [{}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["2025"], "sex": "남"},
            {"op": "get", "indicator": 0, "regions": "all", "years": ["2025"], "sex": "여"},
            {"op": "combine", "a": 0, "b": 1, "how": "diff"},
            {"op": "rank", "of": 2, "top": 1},
        ],
        "answer": {"step": 3, "with": []},
    }
    out, _ = asyncio.run(pe.run(plan, get))
    assert seen == ["남", "여"] and out.regions() == ["서울"] and out.single("서울") == 3.0


def test_rank_keeps_ties_at_the_cut() -> None:
    rows = {"전북": 2.71, "전남": 2.71, "충남": 2.70, "전국": 2.2}
    t = Table({r: {"2025": v} for r, v in rows.items()})
    out = pe.rank(t, top=1)
    assert out.order == ["전북", "전남"] and out.meta["total_regions"] == 3
    assert pe.rank(t, top=2).order == ["전북", "전남"]
    assert pe.rank(t, top=1, ascending=True).order == ["충남"]


def test_steps_are_described_from_what_the_code_ran() -> None:
    """계산 순서는 계획의 설명(why)이 아니라 실행한 단계로 적는다.

    계획이 '인구 증가율의 변화'라고 적어도 실제 계산은 두 시점 값의 증감률이다.
    """
    plan = {
        "indicators": [{}],
        "steps": [
            {
                "op": "get",
                "indicator": 0,
                "regions": "all",
                "years": ["2019", "2024"],
                "why": "증가율 두 시점",
            },
            {
                "op": "change",
                "of": 0,
                "from": "2019",
                "to": "2024",
                "how": "rate",
                "why": "증가율의 변화",
            },
            {"op": "rank", "of": 1, "top": 2, "ascending": True, "why": "증가율 변화 하위"},
            {"op": "filter", "of": 1, "cond": {"gt": 0}},
        ],
        "answer": {"step": 2},
    }
    _, all_, _ = _run(plan)
    text = pe.describe_steps(plan["steps"], all_)
    assert text == (
        "1. 지표0 (2019 · 2024) → 2. 지표0 증감률 (2019→2024) → "
        "3. 지표0 증감률 낮은 순 하위 2곳 → 4. 지표0 증감률이 0보다 큰 지역"
    )
    assert "변화" not in text


def test_aggregate_regions_then_combine_with_one_region() -> None:
    """'상위 2곳 평균 − 가장 낮은 곳': 값 하나끼리는 지역이 달라도 계산한다."""
    plan = {
        "indicators": [{}, {}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
            {"op": "rank", "of": 0, "top": 2},
            {"op": "aggregate", "of": 1, "how": "mean", "over": "regions"},
            {"op": "rank", "of": 0, "top": 1, "ascending": True},
            {"op": "combine", "a": 2, "b": 3, "how": "diff"},
        ],
    }
    out, all_, _ = _run(plan)
    assert all_[2].rows == {"서울·부산 평균": {"2024": 37.5}}
    assert out.rows == {"서울·부산 평균 − 인천": {"2024": 11.5}}
    assert out.meta["scalar"]["a"] == ("서울·부산 평균", 37.5)
    assert out.meta["scalar"]["b"] == ("인천", 26.0)


def test_aggregate_years_and_every_year_filter_on_a_year_range() -> None:
    """구간 years 는 그 사이 모든 해를 가져오고, over years 는 지역마다 합, every 는 매년 조건."""
    data = {
        "가": {"2022": 3.0, "2023": 4.0, "2024": 5.0},
        "나": {"2022": 6.0, "2023": 1.0, "2024": 7.0},
        "전국": {"2022": 4.0, "2023": 4.0, "2024": 4.0},
    }
    seen = []

    async def get(ind, regions, years, sex=None):
        seen.append(years)
        ys = [str(2024 - int(y.split("-")[1])) if "-" in y else "2024" for y in years]
        return Table({r: {y: v[y] for y in ys} for r, v in data.items()}, unit="명")

    steps = [
        {"op": "get", "indicator": 0, "regions": "all", "years": ["latest-2~latest"]},
        {"op": "aggregate", "of": 0, "how": "sum", "over": "years"},
        {"op": "filter", "of": 0, "cond": {"ge": 3}, "every": True},
    ]
    out, all_ = asyncio.run(pe.run({"indicators": [{}], "steps": steps}, get))
    assert seen == [["latest-2", "latest-1", "latest"]]
    assert all_[1].rows["가"] == {"2022~2024": 12.0} and all_[1].rows["나"] == {"2022~2024": 14.0}
    assert out.regions() == ["가"] and out.meta["every"] is True


def _sum_plan(regions) -> dict:
    return {
        "indicators": [{}, {}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": regions, "years": ["latest"]},
            {"op": "aggregate", "of": 0, "how": "sum", "over": "regions"},
        ],
    }


def test_aggregate_of_named_regions_fails_when_one_has_no_value(monkeypatch) -> None:
    """'서울과 부산의 합'에 부산 값이 없으면 서울만 더해 답하지 않는다.

    값이 None인 줄이든 표에 그 지역이 아예 없든 같다.
    """
    monkeypatch.setitem(DATA[0], "부산", {"2019": 28.0, "2024": None})
    with pytest.raises(pe.PlanError) as e:
        _run(_sum_plan(["서울", "부산"]))
    assert e.value.code == "missing_data" and "부산 자료가 없어 합을 낼 수 없음" in e.value.why
    with pytest.raises(pe.PlanError) as e:
        _run(_sum_plan(["서울", "없는 곳"]))
    assert "없는 곳 자료가 없어" in e.value.why
    out, _, _ = _run(_sum_plan(["서울", "대구"]))
    assert out.rows == {"서울·대구 합": {"2024": 73.0}}


def test_aggregate_of_regions_picked_by_a_step_fails_when_one_has_no_value(monkeypatch) -> None:
    """앞 step 이 고른 지역(상위 2곳)의 다른 지표 값을 모을 때도 하나라도 없으면 모으지 않는다."""
    monkeypatch.setitem(DATA[1], "부산", {"2019": 6.0, "2024": None})
    plan = {
        "indicators": [{}, {}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
            {"op": "rank", "of": 0, "top": 2},
            {"op": "get", "indicator": 1, "regions": {"from_step": 1}, "years": ["latest"]},
            {"op": "aggregate", "of": 2, "how": "sum", "over": "regions"},
        ],
    }
    with pytest.raises(pe.PlanError) as e:
        _run(plan)
    assert e.value.step == 3 and "부산 자료가 없어" in e.value.why


def test_aggregate_of_all_regions_skips_the_empty_ones_and_records_them(monkeypatch) -> None:
    """전체 지역을 모을 때는 그해 값이 없는 지역(출범 전 등)을 빼고 모으고, 뺀 지역을 남긴다."""
    monkeypatch.setitem(DATA[0], "인천", {"2019": 25.0, "2024": None})
    out, _, _ = _run(_sum_plan("all"))
    assert out.rows == {"서울·부산·대구 합": {"2024": 108.0}}
    assert out.meta["agg"]["skipped"] == ["인천"]
    monkeypatch.undo()
    out, _, _ = _run(_sum_plan("all"))
    assert "skipped" not in out.meta["agg"]


def test_filter_above_a_value_from_an_earlier_step() -> None:
    """앞 단계의 값 하나를 거르기의 기준으로 쓴다('지역 평균보다 높은 곳')."""
    plan = {
        "indicators": [{}, {}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
            {"op": "aggregate", "of": 0, "how": "mean", "over": "regions"},
            {"op": "filter", "of": 0, "cond": {"above": {"from_step": 1}}},
        ],
    }
    out, _, _ = _run(plan)
    assert out.regions() == ["서울", "부산"]
    assert out.meta["base"] == ("4곳 평균", 33.5)


def test_validation_of_new_ops_and_year_ranges() -> None:
    assert pe.expand_years(["2016~2018", "latest"]) == ["2016", "2017", "2018", "latest"]
    assert pe.expand_years(["latest-2~latest"]) == ["latest-2", "latest-1", "latest"]
    bad = [
        {"op": "get", "indicator": 0, "regions": "all", "years": ["latest-20~latest"]},
        {"op": "aggregate", "of": 0, "how": "mode"},
        {"op": "filter", "of": 0, "cond": {"ge": {"from_step": 1}}},
    ]
    problems = " / ".join(pe.validate(bad, 1))
    assert "구간은 11개 해까지" in problems and "aggregate.how" in problems
    assert "기준 from_step" in problems


@pytest.mark.parametrize(
    ("over", "rows", "expected"),
    [
        ("regions", {"가": {"2024": 0}, "나": {"2024": 100}, "다": {"2024": 10}}, 10),
        ("years", {"가": {"2022": 11, "2023": 3, "2024": 2, "2025": 4}}, 3.5),
    ],
)
def test_median_runs_as_a_regional_or_yearly_aggregate(over, rows, expected) -> None:
    async def get(*args):
        return Table(rows, unit="%")

    steps = [
        {"op": "get", "indicator": 0, "years": ["2024"] if over == "regions" else ["2022~2025"]},
        {"op": "aggregate", "of": 0, "how": "median", "over": over},
    ]
    result, _ = asyncio.run(pe.run({"indicators": [{}], "steps": steps}, get))
    assert result.single(result.regions()[0]) == expected
    assert result.unit == "%" and "중앙값" in result.label


def test_yearly_median_needs_each_requested_year() -> None:
    table = Table({"가": {"2022": 1, "2023": None, "2024": 2}})
    with pytest.raises(pe.PlanError, match="기간 전체의 값이 없어"):
        pe.aggregate(table, "median", "years")


def _two_tables(newer_has_old_year: bool = True):
    """마지막 해가 2025년인 지표와 2020년인 지표의 표를 만든다."""
    data = {
        0: {"서울": {"2020": 90.0, "2025": 100.0}, "부산": {"2020": 45.0, "2025": 50.0}},
        1: {"서울": {"2020": 1000.0}, "부산": {"2020": 800.0}},
    }
    if not newer_has_old_year:
        data[0] = {r: {"2025": v["2025"]} for r, v in data[0].items()}
    asked: list[tuple] = []

    async def get(ind, regions, years, sex=None):
        asked.append((ind, tuple(years)))
        src = data[ind]
        rows = {}
        for e in years:
            last = max(y for r in src.values() for y in r)
            y = last if e == "latest" else e
            if not any(y in v for v in src.values()):
                raise PlanError("out_of_range", None, f"{y} 없음")
            for r, v in src.items():
                rows.setdefault(r, {})[y] = v.get(y)
        return Table(rows, f"지표{ind}", "명", f"지표{ind}")

    return get, asked


def test_combine_aligns_two_latest_years_to_the_common_year() -> None:
    """같은 '최신'을 물었는데 끝 해가 다르면(2025 · 2020) 함께 있는 2020년으로 다시 계산한다."""
    get, asked = _two_tables()
    plan = {
        "indicators": [0, 1],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
            {"op": "get", "indicator": 1, "regions": "all", "years": ["latest"]},
            {"op": "combine", "a": 0, "b": 1, "how": "ratio", "scale": 100},
        ],
    }
    out, _ = asyncio.run(pe.run(plan, get))
    assert out.rows["서울"] == {"2020": 9.0}
    assert out.meta["aligned"] == {"year": 2020, "latest": {"지표0": 2025, "지표1": 2020}}
    assert asked[-2:] == [(0, ("2020",)), (1, ("2020",))]


def test_combine_keeps_mixed_years_and_says_so_when_no_common_year() -> None:
    """함께 있는 해가 없으면 처음 계산대로 두고 각 해를 밝힌다."""
    get, _ = _two_tables(newer_has_old_year=False)
    plan = {
        "indicators": [0, 1],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
            {"op": "get", "indicator": 1, "regions": "all", "years": ["latest"]},
            {"op": "combine", "a": 0, "b": 1, "how": "diff"},
        ],
    }
    out, _ = asyncio.run(pe.run(plan, get))
    assert out.meta["mixed"] == {"지표0": 2025, "지표1": 2020}
    assert "aligned" not in out.meta


def test_combine_leaves_years_the_plan_chose_on_purpose() -> None:
    """질문이 연도를 정했거나 일부러 다른 시점(latest · latest-5)이면 맞추지 않는다."""
    get, asked = _two_tables()
    plan = {
        "indicators": [0, 1],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
            {"op": "get", "indicator": 0, "regions": "all", "years": ["latest-5"]},
            {"op": "combine", "a": 0, "b": 1, "how": "diff"},
        ],
    }
    get0, _ = _two_tables()

    async def by_offset(ind, regions, years, sex=None):
        return await get0(ind, regions, ["2020"] if years == ["latest-5"] else years, sex)

    out, _ = asyncio.run(pe.run(plan, by_offset))
    assert out.rows["서울"] == {"2025": 10.0} and not out.meta


def test_pin_years_keeps_offsets_and_ranges() -> None:
    assert pe._pin_years(["latest", "latest-2"], 2020) == ["2020", "2018"]
    assert pe._pin_years(["latest-2~latest"], 2020) == ["2018~2020"]
    assert pe._year_of("2026.10") == 2026 and pe._year_of("2021~2025") == 2025


def test_parent_moves_districts_to_their_sido_and_next_get_uses_them() -> None:
    """시군구를 속한 시도로 바꾸고 다음 get이 그 시도를 쓴다.

    시도가 겹치면 한 번만 쓴다.
    """
    data = {
        0: {"수원시": {"2024": 9.0}, "화성시": {"2024": 8.0}, "강남구": {"2024": 7.0}},
        1: {"경기도": {"2024": 0.8}, "서울": {"2024": 0.6}, "부산": {"2024": 0.7}},
    }
    asked = []

    async def get(ind, regions, years, sex=None):
        asked.append((ind, regions))
        src = data[ind]
        regs = list(src) if regions == "all" else [r for r in regions if r in src]
        return Table({r: dict(src[r]) for r in regs})

    up = {"수원시": "경기도", "화성시": "경기도", "강남구": "서울"}.get
    plan = {
        "indicators": [{}, {}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
            {"op": "rank", "of": 0, "top": 3},
            {"op": "parent", "of": 1},
            {"op": "get", "indicator": 1, "regions": {"from_step": 2}, "years": ["latest"]},
        ],
    }
    out, all_ = asyncio.run(pe.run(plan, get, {}, up=up))
    assert all_[2].regions() == ["경기도", "서울"]
    assert all_[2].meta["parent"] == {"경기도": ["수원시", "화성시"], "서울": ["강남구"]}
    assert asked[-1] == (1, ["경기도", "서울"]) and set(out.rows) == {"경기도", "서울"}
    with pytest.raises(PlanError):
        asyncio.run(pe.run(plan, get, {}))
    assert pe.validate([{"op": "parent"}], 1)


def test_aggregate_of_one_region_keeps_the_value_as_it_is() -> None:
    """지역이 하나면 모을 것이 없다: 이름에 '경상남도 합'이 붙지 않고 값 그대로."""
    one = Table({"경상남도": {"2006": 5111.0}}, "국제결혼 이주자", "명", "국제결혼 이주자")
    one.meta["cells"] = {"tbl_id": "T", "cells": "항목 인원"}
    out = pe.aggregate(one, "sum")
    assert out.rows == one.rows and out.label == "국제결혼 이주자"
    assert out.meta["cells"] == one.meta["cells"]
    assert out.meta["agg"]["members"] == ["경상남도"] and out.meta["agg"]["single"]
    two = Table({"부산": {"2006": 1.0}, "울산": {"2006": 2.0}}, "x", "명", "x")
    assert pe.aggregate(two, "sum").rows == {"부산·울산 합": {"2006": 3.0}}


def test_sum_of_a_total_cell_and_its_part_keeps_the_total() -> None:
    """합계 칸에 그 안의 칸을 또 더하지 않고 합계만 쓴다.

    '성별 계'에 든 '성별 자녀'가 그런 칸이다. 하위 칸끼리나 다른 표의 값은 더한다.
    """

    def cell(value, cells, tbl="TX_A039"):
        t = Table({"경상남도": {"2006": value}}, "국제결혼 이주자", "명", "국제결혼 이주자")
        t.meta["cells"] = {"tbl_id": tbl, "cells": cells}
        return t

    total, child = cell(5111.0, "항목 인원, 성별 계"), cell(1238.0, "항목 인원, 성별 자녀")
    out = pe.combine(total, child, "sum")
    assert out.rows == {"경상남도": {"2006": 5111.0}}
    assert out.meta["total_only"] == {"dim": "성별", "total": "계", "part": "자녀"}
    male, female = cell(2000.0, "항목 인원, 성별 남"), cell(1873.0, "항목 인원, 성별 여")
    assert pe.combine(male, female, "sum").rows == {"경상남도": {"2006": 3873.0}}
    other_edition = cell(1238.0, "항목 인원, 성별 자녀", tbl="TX_OTHER")
    assert pe.combine(total, other_edition, "sum").rows == {"경상남도": {"2006": 5111.0}}
    births = cell(1238.0, "항목 출생, 성별 자녀", tbl="TX_OTHER")
    assert pe.combine(total, births, "sum").rows == {"경상남도": {"2006": 6349.0}}


def test_aggregate_after_combine_expects_only_the_regions_both_sides_have() -> None:
    """지역 목록이 다른 두 값을 계산하면 공통 지역만 있으면 된다.

    한쪽 목록을 그대로 쓰면 '서울 자료 없음'으로 부산의 값까지 내지 못한다.
    """
    plan = {
        "indicators": [{}, {}],
        "steps": [
            {"op": "get", "indicator": 0, "regions": ["서울", "부산"], "years": ["latest"]},
            {"op": "get", "indicator": 1, "regions": ["부산", "대구"], "years": ["latest"]},
            {"op": "combine", "a": 0, "b": 1, "how": "diff"},
            {"op": "aggregate", "of": 2, "how": "sum", "over": "regions"},
        ],
    }
    out, _, _ = _run(plan)
    assert list(out.rows.values()) == [{"2024": 28.5}]
    assert out.meta["agg"]["members"] == ["부산"]


def test_aggregate_records_regions_the_get_step_had_no_row_for() -> None:
    """가져온 표에 줄이 없던 지역도 합계에서 뺀 지역으로 남긴다."""
    t = Table({"서울": {"2024": 10.0}, "부산": {"2024": 20.0}}, "A", "명", "A")
    t.meta["no_data"] = ["대구"]
    out = pe.aggregate(t, "sum")
    assert out.meta["agg"]["members"] == ["서울", "부산"]
    assert out.meta["agg"]["skipped"] == ["대구"]
