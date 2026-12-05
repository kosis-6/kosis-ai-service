import asyncio
from datetime import date

import pytest

from app.core.config import get_settings
from app.services import qa
from app.services.ask.answers import turn_answer
from app.services.calculation import composite
from app.services.calculation.values import trend_values
from app.services.statistics import indicators, lookup

TODAY = date(2026, 12, 5)


@pytest.fixture(autouse=True)
def stats(monkeypatch):
    monkeypatch.setattr(lookup, "refresh_if_reloaded", lambda: None)
    monkeypatch.setattr(indicators, "_data_years", lambda: (1990, 2025))
    monkeypatch.setattr(get_settings(), "binding_dict_gate", False)
    monkeypatch.setattr(get_settings(), "binding_dict_shadow", False)


def understood(question, indicator, regions=()):
    return qa.correct(
        question,
        {"type": "value", "indicator": indicator, "level": "시도", "regions": list(regions)},
        TODAY,
    )


@pytest.fixture
def age_share_rank(monkeypatch):
    monkeypatch.setattr(indicators, "find_regions", lambda *args: [])
    monkeypatch.setattr(indicators, "resolve_region", lambda *args: {"status": "unknown_region"})
    monkeypatch.setattr(indicators, "latest_year", lambda *args: 2025)

    def rank(name, year, level, sido, top, ascending, sex, ages, target, **kwargs):
        assert (name, year, level, sex, ages) == (
            indicators.AGE_SHARE,
            2025,
            "시군구",
            "계",
            [(9, 24)],
        )
        return {
            "status": "ok",
            "year": year,
            "level": level,
            "indicator": "9~24세 인구 비율",
            "unit": "%",
            "kind": "ratio",
            "order": "높은 순",
            "total_regions": 2,
            "tbl_id": indicators.POP_TABLE,
            "source": "주민등록인구",
            "basis": "연말 주민등록인구",
            "url": None,
            "ranking": [
                {"region": "가시", "value": 20, "rank": 1},
                {"region": "나시", "value": 11, "rank": 2},
            ],
        }

    monkeypatch.setattr(indicators, "rank", rank)


def test_median_question_reaches_the_planner_and_returns_the_measure(monkeypatch, age_share_rank):
    question = "시군구별 청소년 인구 비율의 중앙값은?"
    parsed = understood(question, "총인구")
    base = asyncio.run(qa.answer(parsed, {}, question))
    prompts = []

    async def plan(text):
        prompts.append(text)
        get = {"op": "get", "indicator": 0, "years": ["latest"]}
        if len(prompts) == 1:
            return {"steps": [get], "answer": {"step": 0}}
        return {
            "steps": [get, {"op": "aggregate", "of": 0, "how": "median", "over": "regions"}],
            "answer": {"step": 1},
        }

    monkeypatch.setattr(composite, "_plan", plan)
    out = asyncio.run(turn_answer._composite(question, base, None))
    assert "aggregate(median)" in prompts[1]
    assert out["result"]["value"] == 15.5 and out["result"]["unit"] == "%"
    assert out["sources"][0]["tbl_id"] == indicators.POP_TABLE
    assert "9~24세 인구 비율 중앙값" in out["answer"] and "15.5%" in out["answer"]

    async def no_plan(text):
        return None

    monkeypatch.setattr(composite, "_plan", no_plan)
    missed = asyncio.run(turn_answer._composite(question, base, None))
    assert missed["status"] == "partial_match" and missed["result"]["final"]


@pytest.mark.parametrize(
    "question", ["청소년 인구 비율 시군구별 평균", "시군구별 청소년 인구 비율의 평균"]
)
def test_regional_mean_keeps_the_ratio_and_district_level(question, age_share_rank):
    parsed = understood(question, "총인구")
    assert parsed["region_mean"]
    result = qa.compute(parsed)
    assert result["value"] == 15.5 and result["unit"] == "%"
    assert "시군구" in result["region"]


def test_mean_in_a_published_indicator_does_not_average_the_regions():
    parsed = understood("시군구별 평균 초혼연령", "평균 초혼연령")
    assert parsed["indicator"] == "평균 초혼연령" and parsed["type"] == "rank"
    assert not parsed.get("region_mean")


def test_each_province_is_summed_over_the_requested_years(monkeypatch):
    question = "2022~2024년 시도별 출생아 수 합계"
    parsed = understood(question, "출생아 수")
    base = {"status": "ok", "parsed": parsed, "result": {"indicator": "출생아 수"}}
    calls = []

    def rank(spec, year, level, *args, **kwargs):
        assert spec["name"] == "출생아 수" and level == "시도"
        calls.append(year)
        return {
            "status": "ok",
            "year": year,
            "level": level,
            "unit": "명",
            "kind": "count",
            "order": "높은 순",
            "total_regions": 2,
            "indicator": "출생아 수",
            "source": "인구동향조사",
            "basis": "연간",
            "tbl_id": "DT_BIRTHS",
            "ranking": [
                {"region": "서울", "value": year - 2000, "rank": 1},
                {"region": "부산", "value": 10, "rank": 2},
            ],
        }

    async def plan(text):
        return {
            "steps": [
                {"op": "get", "indicator": 0, "years": ["2022~2024"]},
                {"op": "aggregate", "of": 0, "how": "sum", "over": "years"},
            ],
            "answer": {"step": 1},
        }

    monkeypatch.setattr(lookup, "rank", rank)
    monkeypatch.setattr(composite, "_plan", plan)
    out = asyncio.run(turn_answer._composite(question, base, None))
    assert calls == [2022, 2023, 2024]
    assert out["result"]["listed"]["count"] == 2
    assert "서울(69명)" in out["answer"] and "부산(30명)" in out["answer"]


def test_year_range_and_year_over_year_reach_the_requested_period(monkeypatch):
    monkeypatch.setattr(trend_values, "_lookup_span", lambda *args: (1990, 2025))
    values = {2022: 100, 2023: 120, 2024: 180}

    def trend(spec, region, start, end, *args):
        series = [{"year": y, "value": values[y]} for y in range(start, end + 1) if y in values]
        return {
            "status": "ok",
            "kind": "count",
            "unit": "명",
            "region": region,
            "sex": "계",
            "indicator": spec["name"],
            "series": series,
            "notes": [],
            "change": {"diff": series[-1]["value"] - series[0]["value"], "diff_unit": "명"},
        }

    monkeypatch.setattr(lookup, "trend", trend)
    subject = "출생아 수"
    total = understood("2022~2024년 전국 출생아 수 합계", subject, ["전국"])
    assert qa.compute(total)["value"] == 400
    series = qa.compute(understood("2022~2024년 전국 출생아 수 추이", subject, ["전국"]))
    assert [r["year"] for r in series["series"]] == [2022, 2023, 2024]
    yoy = qa.compute(understood("2024년 전국 출생아 수 전년 대비 증감률", subject, ["전국"]))
    assert [r["year"] for r in yoy["series"]] == [2023, 2024]
    assert yoy["series"][-1]["rate_from_prev"] == 50

    del values[2023]
    missed = qa.compute(total)
    assert missed["status"] == "missing_data" and "2023년" in missed["reason"]
