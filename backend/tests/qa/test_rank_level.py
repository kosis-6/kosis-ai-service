"""순위 단위: 시도 가운데 한 종류(도 · 광역시)만 견주는 순위"""

from app.services.statistics import indicators


def test_province_and_metro_levels_rank_among_sido_of_that_kind() -> None:
    """'가장 높은 도'는 시도 가운데 도끼리의 순위다. 모르는 단위로 떨어지면 시군구 전체 순위를
    '도 순위'라고 답한다 (1위가 군이 된다)"""
    where, params, scope = indicators.rank_where("도")
    assert "r.kind = '시도'" in where and params == ["%도"] and scope == "도"
    where, params, scope = indicators.rank_where("광역시")
    assert "r.kind = '시도'" in where and params == ["%광역시"] and scope == "광역시"
    # 시도 전체 · 시 · 시군구는 그대로
    assert indicators.rank_where("시도") == ("r.kind = '시도'", [], "시도")
    assert indicators.rank_where("시")[2] == "시"
    assert indicators.rank_where("시군구") == ("r.is_basic", [], "시군구")


def test_sido_level_tells_which_levels_read_sido_data() -> None:
    assert all(indicators.sido_level(x) for x in ("시도", "도", "광역시"))
    assert not any(indicators.sido_level(x) for x in ("시군구", "시", None, "동"))


def test_result_names_the_level_actually_ranked() -> None:
    """모르는 단위 값은 시군구 전체로 순위를 매긴다: 결과에도 그렇게 적는다"""
    assert indicators.rank_level("도") == "도"
    assert indicators.rank_level("광역시") == "광역시"
    assert indicators.rank_level("읍면동") == "시군구"
    assert indicators.rank_level(None) == "시군구"
