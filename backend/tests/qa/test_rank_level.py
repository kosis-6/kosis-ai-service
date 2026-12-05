from datetime import date

import pytest

from app.services import qa
from app.services.presentation import wording
from app.services.statistics import indicators


def test_province_and_metro_levels_rank_among_sido_of_that_kind() -> None:
    """'가장 높은 도'는 시도 가운데 도끼리의 순위다.

    모르는 단위로 떨어지면 시군구 전체 순위를 '도 순위'라고 답한다 (1위가 군이 된다).
    """
    where, params, scope = indicators.rank_where("도")
    assert "r.kind = '시도'" in where and params == ["%도"] and scope == "도"
    where, params, scope = indicators.rank_where("광역시")
    assert "r.kind = '시도'" in where and params == ["%광역시"] and scope == "광역시"
    assert indicators.rank_where("시도") == ("r.kind = '시도'", [], "시도")
    assert indicators.rank_where("시")[2] == "시"
    assert indicators.rank_where("시군구") == ("r.is_basic", [], "시군구")


def test_sido_level_tells_which_levels_read_sido_data() -> None:
    assert all(indicators.sido_level(x) for x in ("시도", "도", "광역시"))
    assert not any(indicators.sido_level(x) for x in ("시군구", "시", None, "동"))


def test_result_names_the_level_actually_ranked() -> None:
    """모르는 단위 값은 시군구 전체로 순위를 매긴다: 결과에도 그렇게 적는다."""
    assert indicators.rank_level("도") == "도"
    assert indicators.rank_level("광역시") == "광역시"
    assert indicators.rank_level("읍면동") == "시군구"
    assert indicators.rank_level(None) == "시군구"


@pytest.mark.parametrize(
    "question, parsed_type, indicator, unit, first_region, first_value",
    [
        ("청소년 인구 비율 시군구별 순위", "rank", indicators.AGE_SHARE, "%", "경기도 가시", 20),
        ("청소년 인구 비율 시군구별 순위", "value", indicators.AGE_SHARE, "%", "경기도 가시", 20),
        ("청소년 인구 시군구별 순위", "rank", "총인구", "명", "경기도 나시", 200),
    ],
)
def test_age_population_rank_uses_requested_measure(
    monkeypatch, question, parsed_type, indicator, unit, first_region, first_value
):
    regions = [
        {"region_code": "a", "region_name": "가시", "kind": "시군구", "sido_name": "경기도"},
        {"region_code": "b", "region_name": "나시", "kind": "시군구", "sido_name": "경기도"},
    ]

    def components(codes, y0, y1, sex, band, area, spec):
        assert (codes, y0, y1, sex, band) == (["a", "b"], 2025, 2025, "계", (9, 24))
        return {(2025, "a"): {"total": 600, "band": 120}, (2025, "b"): {"total": 2000, "band": 200}}

    monkeypatch.setattr(indicators, "_data_years", lambda: (1990, 2025))
    monkeypatch.setattr(indicators, "latest_year", lambda *args: 2025)
    monkeypatch.setattr(indicators, "find_regions", lambda *args: [])
    monkeypatch.setattr(indicators, "resolve_region", lambda *args: {"status": "unknown_region"})
    monkeypatch.setattr(
        indicators, "_rows", lambda sql, params: regions if "from regions r" in sql else []
    )
    monkeypatch.setattr(indicators, "_components", components)

    parsed = qa.correct(
        question,
        {"type": parsed_type, "indicator": "총인구", "regions": [], "level": "시도"},
        date(2026, 12, 5),
    )
    assert (parsed["type"], parsed["level"], parsed["indicator"]) == ("rank", "시군구", indicator)
    result = qa.compute(parsed)
    assert result["status"] == "ok"
    assert result["unit"] == unit
    assert result["ranking"][0] == {"region": first_region, "value": first_value, "rank": 1}
    assert f"{first_region}({first_value}{unit})" in wording.summary(result)
