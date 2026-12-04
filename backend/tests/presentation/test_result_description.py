"""계산 결과의 조건과 근거를 설명하는 형식."""

from app.services.presentation import result_description


def trend(first: int, last: int) -> dict:
    return {
        "status": "ok",
        "indicator": "총인구",
        "source": "주민등록인구 (DT_X)",
        "region": "부산광역시",
        "series": [{"year": y, "value": 1} for y in range(first, last + 1)],
        "change": {"diff": 1, "rate": 0.1},
        "unit": "명",
    }


def test_describe_tells_the_shape_of_a_trend() -> None:
    text = result_description.describe(trend(2019, 2023))
    # 처음 · 끝 해의 값과 변화량이 답에 있다는 것: '두 해 비교'를 추이로 답해도 막지 않게
    assert (
        "형태: 2019년 값과 2023년 값, 그 사이 변화량 · 증감률 (사이 연도의 값도 함께 보임)" in text
    )
    assert "기간: 2019~2023년 (5개 연도)" in text
    assert "연도:" not in text


def test_describe_ranking_says_how_many_are_shown() -> None:
    result = {
        "status": "ok",
        "indicator": "혼인 건수",
        "level": "시도",
        "order": "낮은 순",
        "total_regions": 17,
        "ranking": [{"region": n} for n in ("세종", "제주", "울산", "광주")],
        "year": 2024,
    }
    text = result_description.describe(result, {"top": 3})
    # 낮은 순의 앞 세 곳은 하위 3곳이다 ('상위'로 적으면 판정이 하위를 물은 답을 막는다)
    assert "시도 순위 (낮은 순), 전체 17곳 중 하위 3곳을 답함 (위에서부터 세종, 제주, 울산)" in text
    assert "연도: 2024년" in text
    high = result_description.describe({**result, "order": "높은 순"}, {"top": 3})
    assert "전체 17곳 중 상위 3곳을 답함" in high


def test_describe_ranking_of_every_region_is_a_list_of_values() -> None:
    # '시도별 고령인구 비율': 모든 시도 값을 정렬해 보인 답을 '순위'로만 적으면 판정이 막는다
    ranking = [{"region": f"시도{i}"} for i in range(17)]
    result = {
        "status": "ok",
        "indicator": "고령인구 비율",
        "level": "시도",
        "order": "높은 순",
        "total_regions": 17,
        "ranking": ranking,
        "year": 2025,
    }
    text = result_description.describe(result)
    assert "형태: 시도별 값 전부 — 17곳 모두의 값을 높은 순으로 정렬해 보임" in text


def test_describe_split_answer_and_single_value() -> None:
    one = {"status": "ok", "indicator": "사망자 수", "year": 2024, "sex": "남", "unit": "명"}
    other = {**one, "sex": "여"}
    text = result_description.describe({"status": "ok", "split": [one, other]})
    assert text.startswith("(답을 남 · 여 따로 계산해 함께 보여 줌: 2개)")
    assert text.count("형태: 값 하나") == 2
    assert "성별: 남" in text


def test_split_header_names_the_axis_the_values_differ_on() -> None:
    """지표가 다른 두 값은 성별 칸이 '계'와 빈 값으로 달라도 남녀로 나눈 답이 아니다"""
    birth = {"status": "ok", "indicator": "출생아 수", "sex": "계", "value": 47445, "unit": "명"}
    dogs = {"status": "ok", "indicator": "개 보유 가구", "value": 362646, "unit": "가구"}
    text = result_description.describe({"status": "ok", "split": [birth, dogs]})
    assert text.startswith("(답을 지표마다 계산해 함께 보여 줌: 2개)")
    seoul = {**birth, "region": "서울특별시"}
    busan = {**birth, "region": "부산광역시"}
    assert result_description.describe({"status": "ok", "split": [seoul, busan]}).startswith(
        "(답을 지역마다 계산해"
    )
    both = [{**seoul, "sex": "남"}, {**seoul, "sex": "여"}, {**busan, "sex": "남"}]
    assert result_description.describe({"status": "ok", "split": both}).startswith(
        "(답을 지역 · 남 · 여마다 계산해"
    )


def test_describe_is_none_without_a_value_answer() -> None:
    assert result_description.describe(None) is None
    assert result_description.describe({"status": "out_of_range"}) is None


def test_describe_says_summed_values_were_added() -> None:
    # 두 지역을 더한 답은 "지역: A + B"만이 아니라 더했다는 말이 있어야
    # 판정이 "더해야 함"으로 막지 않는다
    res = {
        "status": "ok",
        "indicator": "출생아 수",
        "region": "전라남도 + 전라북도",
        "value": 30,
        "members": [{"region": "전라남도", "value": 10}, {"region": "전라북도", "value": 20}],
        "year": 2024,
    }
    text = result_description.describe(res)
    assert "합계" in text and "전라남도, 전라북도를 더한 값 (2개)" in text


def test_describe_shows_compare_line_of_split_answer() -> None:
    # 두 지표를 나란히 비교한 답: 결과의 notes(비교 한 줄)가 요약에 들어가야
    # "비교해야 함"으로 막지 않는다
    a = {"status": "ok", "indicator": "혼인 건수", "year": 2024, "unit": "건"}
    b = {"status": "ok", "indicator": "이혼 건수", "year": 2024, "unit": "건"}
    res = {"status": "ok", "split": [a, b], "notes": ["혼인 건수가 이혼 건수보다 100건 많습니다"]}
    text = result_description.describe(res)
    assert "지표마다" in text and "함께 적은 것: 혼인 건수가 이혼 건수보다 100건 많습니다" in text


def test_describe_shows_which_larger_verdict() -> None:
    a = {"status": "ok", "indicator": "출생아 수", "year": 2024, "unit": "명"}
    b = {"status": "ok", "indicator": "사망자 수", "year": 2024, "unit": "명"}
    verdict = {"larger": "사망자 수", "line": "사망자 수가 많습니다"}
    res = {"status": "ok", "split": [a, b], "verdict": verdict}
    text = result_description.describe(res)
    assert "형태: 두 값 비교 — 큰 쪽 판정 (사망자 수가 많습니다)" in text


def test_describe_orders_categories_by_value_and_says_top_n() -> None:
    # 분류 순위 답: 구분이 표 순서대로 들어 있어도 값이 큰 순으로, 상위 몇 개를 답했는지 적는다
    res = {
        "status": "ok",
        "indicator": "x",
        "categories": [
            {"label": "가", "value": 1},
            {"label": "나", "value": 30},
            {"label": "다", "value": 20},
        ],
    }
    text = result_description.describe(res, {"top": 2})
    assert "형태: 구분별 순위 (값이 큰 순), 3개 중 상위 2개를 답함 (나, 다)" in text
    assert "값이 큰 순으로 (나, 다, 가)" in result_description.describe(res)


def test_describe_says_cells_were_summed() -> None:
    # 11/30 S-16: 걸어서 + 자전거를 더한 답이 '구분별 값'으로 보여 판정이 "합산해야 함"으로 막았다
    res = {
        "status": "ok",
        "indicator": "통근 통학 인구",
        "value": 7525077,
        "parts_op": {"op": "sum", "labels": ["걸어서", "자전거"]},
        "categories": [
            {"label": "걸어서", "value": 7083654},
            {"label": "자전거", "value": 441423},
        ],
    }
    text = result_description.describe(res)
    assert "형태: 합계 — 걸어서, 자전거를 더한 값" in text
    assert "구분별 값" not in text


def test_describe_composition_lists_its_parts_not_one_value() -> None:
    # 11/29 점검: 구성비 답이 '형태: 값 하나'로 보여 판정이 "값 하나로 답함"으로 막았다
    res = {
        "status": "ok",
        "indicator": "인구 구성",
        "region": "서울특별시",
        "year": 2020,
        "by": "age",
        "parts": [
            {"label": "유소년인구(0~14세)", "share": 10.3},
            {"label": "생산연령인구(15~64세)", "share": 73.56},
            {"label": "고령인구(65세 이상)", "share": 16.15},
        ],
    }
    text = result_description.describe(res, {"type": "composition"})
    assert "형태: 값 하나" not in text
    assert (
        "형태: 구성비 — 전체를 3개 항목으로 나눈 비중 (유소년인구(0~14세) 10.3%,"
        " 생산연령인구(15~64세) 73.56%, 고령인구(65세 이상) 16.15%)"
    ) in text


def test_describe_composition_shows_the_counts_the_answer_shows() -> None:
    """답은 '807,478명 (8.68%)'인데 비중만 보이면 '연령별 인구'를 물은 답이 막힌다"""
    res = {
        "status": "ok",
        "indicator": "인구 구성",
        "unit": "%",
        "by": "age",
        "parts": [
            {"label": "유소년인구(0~14세)", "count": 807478, "share": 8.68},
            {"label": "고령인구(65세 이상)", "count": 1900102, "share": 20.43},
        ],
    }
    text = result_description.describe(res, {"type": "composition"})
    assert "항목마다 수(명)와 비중(%)을 함께 답함 (유소년인구(0~14세) 807,478명 · 8.68%" in text
    assert "단위: 명, %" in text


def test_describe_age_bands_by_sex_as_people_not_shares() -> None:
    """비중으로 적으면 판정이 "인구 수를 물었는데 구성비로 답함"으로 막는다"""
    part = {
        "indicator": "연령대별 인구",
        "unit": "명",
        "region": "전국",
        "year": 2025,
        "by": "age",
        "parts": [
            {"label": "0~4세", "count": 642614, "share": 2.53},
            {"label": "5~9세", "count": 874056, "share": 3.44},
        ],
    }
    res = {"status": "ok", "split": [{**part, "sex": sex} for sex in ("남", "여")]}
    text = result_description.describe(res, {"type": "composition", "by": "age_sex"})
    assert "2개 구분마다의 사람 수 (0~4세 642,614명, 5~9세 874,056명)" in text
    assert "구성비" not in text and "%" not in text


def test_describe_month_sum_says_all_months_were_added() -> None:
    # 달 묶음 합: 달 이름을 넷만 적으면 판정이 "1~4월만 더함"으로 봤다 → 범위와 달 수를 적는다
    res = {
        "status": "ok",
        "indicator": "혼인 건수",
        "year": 2025,
        "months": [1, 6],
        "members": [{"region": f"{m}월", "value": 1} for m in range(1, 7)],
    }
    assert "형태: 합계 — 1~6월 6개 달의 값을 모두 더한 값" in result_description.describe(res)


def test_describe_says_which_of_two_split_values_is_larger() -> None:
    # 남 · 여를 따로 계산한 답: 결과에 비교 줄이 없어도 요약이 큰 쪽과 차이를 적는다
    part = {"status": "ok", "indicator": "이혼 건수", "unit": "건", "year": 2025}
    split = [{**part, "sex": "남", "value": 120}, {**part, "sex": "여", "value": 300}]
    assert (
        "형태: 두 값을 각각 답하고 비교도 덧붙임 — 큰 쪽 여성 (차이 180건)"
        in result_description.describe({"status": "ok", "split": split})
    )
    split = [{**part, "region": "가", "value": 5}, {**part, "region": "나", "value": 5}]
    assert "가와 나가 같음" in result_description.describe({"status": "ok", "split": split})


def test_two_different_indicators_are_not_described_as_a_comparison():
    """'2020년 서울 출생아 수랑 외국인주민 수': 둘 다 '명'이라 '큰 쪽 서울특별시 (차이 396,998명)'이
    붙어 판정이 '형태가 다름'으로 걸었다 (11/29). 대상이 같을 때(남 · 여, 지역 둘)만 비교한다"""
    from app.services.presentation import result_description

    base = {"status": "ok", "region": "서울특별시", "year": 2020, "unit": "명", "kind": "count"}
    two = {
        "status": "ok",
        "split_by": "indicator",
        "split": [
            {**base, "indicator": "출생아 수", "value": 47445},
            {**base, "indicator": "외국인주민 수", "value": 444443},
        ],
    }
    assert result_description.BOTH_AND_COMPARE not in result_description.describe(two)
    sexes = {
        "status": "ok",
        "split": [
            {**base, "indicator": "출생아 수", "sex": "남", "value": 2},
            {**base, "indicator": "출생아 수", "sex": "여", "value": 1},
        ],
    }
    assert (
        "형태: 두 값을 각각 답하고 비교도 덧붙임 — 큰 쪽 남성 (차이 1명)"
        in result_description.describe(sexes)
    )


def test_describe_explains_couple_table_totals() -> None:
    # 부부 혼인 표에서 남편 · 아내 총계 두 칸을 고른 답: 둘이 같은 전체 건수라는 것을 요약에 적는다
    res = {
        "status": "ok",
        "indicator": "혼인",
        "formula": "KOSIS 공표 값 (남편의 혼인종류별 총계, 아내의 혼인종류별 총계)",
        "value": 100,
        "unit": "건",
        "year": 2025,
    }
    text = result_description.describe(res)
    assert "참고: 부부 단위 표라 남편 쪽과 아내 쪽 총계는 같은 전체 건수" in text


def test_describe_does_not_call_a_measured_value_a_projection() -> None:
    """총인구 기준 안내('…장래추계인구(7월 1일 기준)와는 값이 다릅니다')가 붙은 실측값 (11/29)"""
    note = (
        "인구는 기준이 여럿입니다. 주민등록인구(내국인)로 답했습니다. 외국인을 포함하는 "
        "인구총조사 인구(11월 1일 기준)나 장래추계인구(7월 1일 기준)와는 값이 다릅니다"
    )
    base = {"status": "ok", "indicator": "총인구", "region": "서울특별시", "unit": "명"}
    measured = result_description.describe(
        {**base, "year": 2023, "value": 9386034, "notes": [note]}
    )
    assert measured and "추계값" not in measured
    projected = result_description.describe(
        {**base, "year": 2040, "value": 8000000, "scenario": "중위", "notes": []}
    )
    assert projected and "장래추계 통계표의 추계값" in projected


def test_describe_couple_count_rewrites_the_sex_formula() -> None:
    """성별 '계'가 없는 부부 단위 표의 남자 칸: 계산 줄 자체가 전체 건수라고 말한다 (11/29)"""
    note = "말하지 않은 구분은 합계·기본값으로 계산했습니다 (성별: 남자 기준 (부부 단위 건수))"
    res = {
        "status": "ok",
        "indicator": "이혼 건수",
        "formula": "KOSIS 공표 값 (성별 남자)",
        "notes": [note],
        "value": 10,
        "unit": "건",
        "year": 2021,
    }
    text = result_description.describe(res)
    assert "계산: 전체 이혼 건수 (부부 단위 표라 남자 칸이 곧 전체 건수, 성별 구분 아님)" in text
    assert "(성별 남자)" not in text and "참고: 부부" not in text


def test_describe_change_ranking_names_its_two_years() -> None:
    """변화량 순위: '연도: 끝 해' 대신 두 해의 차이로 매긴 순위라는 것"""
    res = {
        "status": "ok",
        "indicator": "총인구 변화량",
        "level": "시도",
        "order": "증가 폭이 큰 순",
        "total_regions": 17,
        "year": 2024,
        "change_from": 2019,
        "unit": "명",
        "ranking": [
            {"region": "가", "rank": 1, "value": 5},
            {"region": "나", "rank": 2, "value": 3},
        ],
    }
    text = result_description.describe(res)
    assert "기간: 2019년 → 2024년 변화량(두 해 값의 차이)으로 매긴 순위" in text
    assert "연도: 2024년" not in text
    plain = {k: v for k, v in res.items() if k != "change_from"}
    assert "연도: 2024년" in result_description.describe(plain)


def test_describe_says_the_region_that_did_not_exist_that_year() -> None:
    """그 해에 없던 지역을 빼고 답한 것: 판정이 조건 누락으로 보지 않게 요약에 밝힌다"""
    result = {
        "status": "ok", "indicator": "총인구", "region": "대전광역시", "value": 1503664,
        "year": 2010, "unit": "명", "absent_regions": [{"region": "세종특별자치시", "born": 2012}],
    }  # fmt: skip
    text = result_description.describe(result, {"type": "compare"})
    assert "자료 없는 지역: 세종특별자치시 — 2012년에 생겨 2010년 값이 없어" in text


def test_describe_shows_the_age_band_the_table_path_summed() -> None:
    """표 경로가 연령 칸을 묶어 더한 답: 계산 줄에 연령이 없어도 요약에 연령 줄을 적는다"""
    result = {
        "status": "ok", "indicator": "30대 혼인한 남자 수", "region": "전국", "value": 65458,
        "year": 1978, "sex": "남", "unit": "건", "formula": "KOSIS 공표 값 (성별 남자)",
        "age_cells": {"band": [30, 39], "count": 10},
    }  # fmt: skip
    text = result_description.describe(result, {"type": "value"})
    assert "연령: 30~39세 (연령 칸 10개를 더함)" in text
    older = {**result, "age_cells": {"band": [65, None], "count": 4}}
    assert "연령: 65세 이상 (연령 칸 4개를 더함)" in result_description.describe(older, {})


def test_describe_shows_the_threshold_the_plan_chose() -> None:
    """'많은 편': 기준이 없어 3곳으로 정한 답은 판정이 조건 누락 · 임의 해석으로 걸지 않게"""
    result = {
        "status": "ok", "indicator": "출생아 수", "region": "경기도", "value": 76309,
        "year": 2025, "unit": "명",
        "assumed": ["질문에 정해진 기준이 없어 17곳 중 값이 많은 3곳으로 보았습니다"],
    }  # fmt: skip
    text = result_description.describe(result, {"type": "rank"})
    assert "정한 기준: 질문에 정해진 기준이 없어 17곳 중 값이 많은 3곳" in text


def test_describe_says_the_years_were_aligned() -> None:
    note = "두 자료가 함께 있는 가장 최근 해인 2020년 값으로 맞춰 계산했습니다"
    result = {
        "status": "ok", "indicator": "x", "region": "서울", "value": 9.0, "year": 2020,
        "unit": "%", "times": [note],
    }  # fmt: skip
    assert f"시점: {note}" in result_description.describe(result, {"type": "rank"})


def test_describe_says_two_year_compare_is_answered_as_trend() -> None:
    # 11/30 S-50: "2010년과 2025년 비교"를 추이로 답했는데 판정이 "기간이 다름"으로 막았다
    series = [{"year": y, "value": 10 - (y - 2010)} for y in range(2010, 2026)]
    res = {"status": "ok", "indicator": "총인구", "region": "서울특별시", "series": series}
    text = result_description.describe(res, {"two_points": [2010, 2025]})
    assert "2010년과 2025년 두 시점을 견준 질문은 그 사이 연도를 함께 보여 주는 추이로" in text
    assert "형태 설명" not in result_description.describe(res, {})
    assert "형태 설명" not in result_description.describe(res, {"two_points": [2015, 2025]})


def test_describe_sum_names_only_the_cells_it_added() -> None:
    # #291 리뷰: 한 칸이 비어도 '걸어서, 자전거를 더한 값'으로 적었다
    res = {
        "status": "ok",
        "indicator": "통근 통학 인구",
        "value": 7083654,
        "parts_op": {"op": "sum", "labels": ["걸어서"], "missing": ["자전거"]},
        "categories": [
            {"label": "걸어서", "value": 7083654},
            {"label": "자전거", "value": None},
        ],
    }
    text = result_description.describe(res)
    assert "형태: 합계 — 걸어서를 더한 값. 자전거은(는) 자료가 없어 더하지 않음" in text


def test_two_points_line_needs_both_years_in_the_series() -> None:
    # #291 리뷰: 첫해(2010)가 비어 실제로는 2011 → 2012 를 계산했는데 2010 → 2012 로 전하면 안 된다.
    # 추이는 빈 해를 series 에 넣지 않으므로 처음 해가 달라 설명 줄을 붙이지 않는다
    series = [{"year": 2011, "value": 10}, {"year": 2012, "value": 9}]
    res = {"status": "ok", "indicator": "총인구", "region": "서울특별시", "series": series}
    assert "형태 설명" not in result_description.describe(res, {"two_points": [2010, 2012]})


def test_describe_ranking_shows_values_of_each_category() -> None:
    # 지표 이름이 '인구'뿐이라 판정이 "신자 수를 물었으나 전체 인구수로 답함"으로 막았다:
    # 순위 값이 구분마다의 수라는 것과 그 값을 보인다
    res = {
        "status": "ok",
        "indicator": "인구",
        "value": 10726463,
        "parts_op": {
            "op": "rank",
            "dim": "종교",
            "top": 2,
            "of": 9,
            "labels": ["불교", "기독교(개신교)"],
            "values": ["10,726,463명", "8,616,438명"],
        },  # fmt: skip
        "categories": [
            {"label": "불교", "value": 10726463},
            {"label": "기독교(개신교)", "value": 8616438},
        ],
    }
    text = result_description.describe(res)
    assert "값은 종교 칸마다의 수 (전체 합계 아님)" in text
    assert "(불교 10,726,463명, 기독교(개신교) 8,616,438명)" in text


def test_describe_aging_index_shows_times() -> None:
    res = {"status": "ok", "indicator": "노령화지수", "value": 1157.87, "year": 2025,
           "unit": "유소년인구 100명당 명"}  # fmt: skip
    text = result_description.describe(res)
    assert "배수: 65세 이상 인구가 0~14세 인구의 약 11.6배입니다." in text


def test_describe_shows_both_values_and_tables_of_a_divided_answer() -> None:
    """두 통계표의 값을 나눈 답: 분모 쪽 값과 표도 적는다 (분자 표만 보이면 '분모를 가져와야 함')"""
    result = {
        "status": "ok", "indicator": "인구 중 등록외국인 수 비율", "unit": "%", "value": 1.11,
        "method": "cross", "formula": "등록외국인 수 ÷ 인구 × 100",
        "source": "법무부, 등록외국인 현황 (DT_A)", "tbl_id": "DT_A",
        "extra_sources": [{"source": "행정안전부, 인구수 (DT_B)", "tbl_id": "DT_B"}],
        "operands": [
            {"label": "등록외국인 수", "value": 6178, "unit": "명", "tbl_id": "DT_A"},
            {"label": "인구", "value": 556330, "unit": "명", "tbl_id": "DT_B"},
        ],
    }  # fmt: skip
    text = result_description.describe(result)
    assert "이미 가져와 나눈 두 값: 등록외국인 수 6,178명 (DT_A) ÷ 인구 556,330명 (DT_B)" in text
    assert "사용한 통계표: 법무부, 등록외국인 현황 (DT_A) / 행정안전부, 인구수 (DT_B)" in text
    assert "이미 가져와 나눈" not in result_description.describe({**result, "method": "lookup"})
    # 계산은 답이 한 그대로 적는다: 차이 · 합을 '÷'로 적지 않는다
    marriages = {"label": "혼인 건수", "value": 30, "unit": "건", "tbl_id": "DT_A"}
    divorces = {"label": "이혼 건수", "value": 12, "unit": "건", "tbl_id": "DT_B"}
    gap = {**result, "unit": "건", "value": 18, "operands": [marriages, divorces]}
    text = result_description.describe({**gap, "cross": {"form": "diff"}})
    assert "이미 가져와 뺀 두 값: 혼인 건수 30건 (DT_A) − 이혼 건수 12건 (DT_B)" in text
    text = result_description.describe({**gap, "value": 42, "cross": {"form": "sum"}})
    assert "이미 가져와 더한 두 값: 혼인 건수 30건 (DT_A) + 이혼 건수 12건 (DT_B)" in text


def test_describe_shows_the_stage_the_answer_states() -> None:
    """단계를 물은 말에 값이 든 단계를 답 문장에 적었으면 요약에도 적는다 (없으면 판정이 '단계로
    답해야 함'으로 건다)"""
    result = {
        "status": "ok", "indicator": "고령인구 비율", "value": 20.03, "unit": "%", "year": 2024,
        "region": "전국", "stage": "초고령 사회(20% 이상)에 해당합니다",
    }  # fmt: skip
    text = result_description.describe(result)
    assert "단계: 20.03%는 초고령 사회(20% 이상)에 해당합니다" in text
    assert "단계:" not in result_description.describe({**result, "stage": None})
