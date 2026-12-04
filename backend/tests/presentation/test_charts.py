from app.schemas.ask import Chart
from app.services.presentation import charts

BASE = {"status": "ok", "indicator": "합계출산율", "unit": "가임여성 1명당 명", "sex": "계"}


def test_series_is_line() -> None:
    series = [{"year": 2022, "value": 0.593}, {"year": 2023, "value": 0.552}]
    chart = charts.build({**BASE, "region": "서울특별시", "series": series})
    assert chart["type"] == "line" and chart["category"] == "연도"
    assert chart["title"] == "서울특별시 합계출산율 2022~2023년"
    assert chart["rows"] == [{"label": "2022", "value": 0.593}, {"label": "2023", "value": 0.552}]
    assert chart["unit"] == "가임여성 1명당 명"
    Chart(**chart)


def test_series_keeps_missing_year_as_gap() -> None:
    series = [{"year": y, "value": v} for y, v in ((2020, 1.0), (2021, None), (2022, 3.0))]
    assert [r["value"] for r in charts.build({**BASE, "series": series})["rows"]] == [
        1.0,
        None,
        3.0,
    ]
    one = [{"year": 2020, "value": 1.0}, {"year": 2021, "value": None}]
    assert charts.build({**BASE, "series": one}) is None


def test_region_values_are_bars() -> None:
    values = [
        {"region": "부산광역시", "value": 23.9},
        {"region": "세종특별자치시", "value": None},
        {"region": "서울특별시", "value": 19.44},
    ]
    chart = charts.build(
        {**BASE, "indicator": "고령인구 비율", "unit": "%", "year": 2024, "values": values}
    )
    assert chart["type"] == "bar" and chart["title"] == "2024년 고령인구 비율"
    assert [r["label"] for r in chart["rows"]] == ["부산광역시", "서울특별시"]


def test_long_ranking_is_cut_with_note() -> None:
    ranking = [{"region": f"지역{i}", "value": 100 - i, "rank": i + 1} for i in range(40)]
    chart = charts.build(
        {**BASE, "sex": "여", "year": 2024, "order": "높은 순", "ranking": ranking}
    )
    assert chart["title"] == "2024년 합계출산율 (여) (높은 순)"
    assert len(chart["rows"]) == charts.MAX_BARS and chart["rows"][0]["label"] == "지역0"
    assert "40개 지역 중 위에서 15개" in chart["note"]


def test_composition_is_parts_or_bars() -> None:
    parts = [
        {"label": "유소년인구(0~14세)", "count": 835816, "share": 8.96},
        {"label": "생산연령인구(15~64세)", "count": 6682364, "share": 71.61},
        {"label": "고령인구(65세 이상)", "count": 1813648, "share": 19.44},
    ]
    result = {
        "status": "ok",
        "indicator": "인구 구성",
        "unit": "%",
        "region": "서울특별시",
        "year": 2024,
    }
    chart = charts.build({**result, "parts": parts})
    assert chart["type"] == "parts" and chart["title"] == "2024년 서울특별시 인구 구성"
    assert chart["rows"][1] == {"label": "생산연령인구(15~64세)", "value": 71.61, "count": 6682364}
    assert chart["unit"] == "%" and chart["count_unit"] == "명"
    Chart(**chart)

    many = [{"label": f"항목{i}", "count": i, "share": float(i)} for i in range(1, 9)]
    chart = charts.build({**result, "count_unit": "건", "parts": many})
    assert chart["type"] == "bar" and chart["rows"][0]["label"] == "항목8"
    assert chart["count_unit"] == "건"


def test_no_chart_for_single_value_or_refusal() -> None:
    assert charts.build({**BASE, "region": "부산광역시", "year": 2024, "value": 23.9}) is None
    assert charts.build({"status": "missing_year", "reason": "..."}) is None
    assert charts.build({**BASE, "split": [{"series": [{"year": 1, "value": 1}]}]}) is None
    assert charts.build(None) is None


def test_region_trends_are_several_lines() -> None:
    seoul = {
        **BASE,
        "region": "서울특별시",
        "series": [{"year": 2022, "value": 0.59}, {"year": 2023, "value": 0.55}],
    }
    busan = {
        **BASE,
        "region": "부산광역시",
        "series": [{"year": 2023, "value": 0.66}, {"year": 2024, "value": 0.68}],
    }
    chart = charts.build({"status": "ok", "split_by": "region", "split": [seoul, busan]})
    assert chart["type"] == "line" and chart["series"] == ["서울특별시", "부산광역시"]
    assert chart["title"] == "합계출산율 2022~2024년" and chart["unit"] == "가임여성 1명당 명"
    assert [r["values"] for r in chart["rows"]] == [[0.59, None], [0.55, 0.66], [None, 0.68]]
    assert chart["crowded"] is False
    Chart(**chart)
    names = [f"지역{i}" for i in range(charts.MAX_LINES + 2)]
    many = {"status": "ok", "split_by": "region",
            "split": [{**seoul, "region": n} for n in names]}  # fmt: skip
    crowded = charts.build(many)
    assert crowded["series"] == names
    # 겹쳐 그릴지는 서버가 정해 싣는다: 화면은 이 값을 따른다 (11/26 리뷰: 서버는 막대로
    # 바꿨다고 하고 화면은 지역별 꺾은선을 그렸다)
    assert crowded["crowded"] is True and Chart(**crowded).crowded is True
    nested = {"status": "ok", "split_by": "region", "split": [{"split": [seoul]}, busan]}
    assert charts.build(nested) is None


def test_crowded_follows_the_flag_and_counts_only_old_charts() -> None:
    assert charts.crowded({"type": "line", "series": ["가", "나"], "crowded": True})
    assert not charts.crowded({"type": "line", "series": list("가나다라마바사"), "crowded": False})
    # 이 값이 생기기 전에 저장된 대화의 차트는 선 수로 센다
    assert charts.crowded({"type": "line", "series": list("가나다라마바사")})
    assert not charts.crowded({"type": "bar", "series": None})


def test_region_trends_require_comparable_indicators_units_and_sexes():
    import copy

    a = {
        **BASE,
        "region": "서울",
        "sex": "계",
        "series": [
            {"year": 2022, "value": 10},
            {"year": 2023, "value": 20},
        ],
    }
    for change in ({"indicator": "다른 지표"}, {"unit": "%"}, {"sex": "여"}, {"unit": None}):
        result = {
            "status": "ok",
            "split_by": "region",
            "split": [a, {**a, "region": "부산", **change}],
        }
        before = copy.deepcopy(result)
        assert charts.build(result) is None
        assert "기준이 달라" in charts.omission_reason(result)
        assert result == before


def test_region_trends_require_two_real_points_per_region_and_unique_years():
    a = {
        **BASE,
        "region": "서울",
        "series": [
            {"year": 2022, "value": 10},
            {"year": 2023, "value": 20},
        ],
    }
    for series in (
        [{"year": 2022, "value": None}, {"year": 2023, "value": 20}],
        [{"year": 2022, "value": float("inf")}, {"year": 2023, "value": 20}],
        [{"year": 2022, "value": 10}, {"year": 2022, "value": 20}],
    ):
        result = {"status": "ok", "split_by": "region", "split": [a, {**a, "series": series}]}
        assert charts.build(result) is None
        assert charts.omission_reason(result)


def test_non_finite_values_are_not_sent_to_charts():
    assert (
        charts.build(
            {
                **BASE,
                "series": [
                    {"year": 2020, "value": float("nan")},
                    {"year": 2021, "value": 10},
                    {"year": 2022, "value": 20},
                ],
            }
        )["rows"][0]["value"]
        is None
    )
    assert (
        charts.build(
            {
                **BASE,
                "values": [
                    {"region": "서울", "value": float("inf")},
                    {"region": "부산", "value": 1},
                ],
            }
        )
        is None
    )


def _bars(key: str, n: int) -> dict:
    items = [{"region": f"지역{i}", "value": 100 - i, "rank": i + 1} for i in range(n)]
    return charts.build({**BASE, "year": 2024, key: items})


def test_bars_are_cut_only_past_fifteen() -> None:
    for key in ("values", "ranking"):
        exact = _bars(key, charts.MAX_BARS)
        assert len(exact["rows"]) == charts.MAX_BARS and exact["note"] is None
        over = _bars(key, charts.MAX_BARS + 1)
        assert len(over["rows"]) == charts.MAX_BARS
        assert f"전체 {charts.MAX_BARS + 1}개 지역 중" in over["note"]


def test_long_comparison_keeps_the_highest_and_lowest() -> None:
    """11/27 차트 점검: 17개 시도 비교에서 답은 '가장 낮은 지역은 세종'인데 막대에 세종이 없었다"""
    values = [{"region": f"지역{i}", "value": float(v)} for i, v in enumerate(range(20, 37))]
    values.insert(5, {"region": "가장 낮은 곳", "value": 1.0})
    values.insert(9, {"region": "가장 높은 곳", "value": 99.0})
    chart = charts.build({**BASE, "year": 2024, "values": values})
    labels = [r["label"] for r in chart["rows"]]
    assert len(labels) == charts.MAX_BARS
    assert "가장 낮은 곳" in labels and "가장 높은 곳" in labels
    # 남긴 막대는 원래 순서를 지킨다
    order = [v["region"] for v in values]
    assert labels == sorted(labels, key=order.index)
    assert "가장 높은 곳과 가장 낮은 곳은 포함" in chart["note"]


def test_long_comparison_keeps_the_same_tied_lowest_as_the_answer() -> None:
    from app.services import qa

    values = [{"region": f"지역{i}", "value": 17 - i if i < 15 else 1} for i in range(17)]
    result = {**BASE, "year": 2024, "values": values, "gap": 16, "gap_unit": BASE["unit"]}
    chart = charts.build(result)
    assert "가장 낮은 지역은 지역16" in qa.summary(result)
    assert len(chart["rows"]) == charts.MAX_BARS
    assert chart["rows"][-1]["label"] == "지역16"


def test_ranking_cut_stays_the_top_fifteen() -> None:
    """순위는 위에서부터 자른다 (중간에 꼴찌를 끼우면 순위가 이어지지 않는다)"""
    chart = _bars("ranking", charts.MAX_BARS + 5)
    assert [r["label"] for r in chart["rows"]] == [f"지역{i}" for i in range(charts.MAX_BARS)]
    assert f"위에서 {charts.MAX_BARS}개" in chart["note"]


def test_ranking_keeps_its_own_order() -> None:
    ranking = [
        {"region": "가", "value": 1, "rank": 1},
        {"region": "나", "value": 3, "rank": 2},
        {"region": "다", "value": 2, "rank": 3},
    ]
    chart = charts.build({**BASE, "year": 2024, "ranking": ranking})
    assert [r["label"] for r in chart["rows"]] == ["가", "나", "다"]


def _whole(n: int) -> list[dict]:
    """항목1 < 항목2 < … 이고 합이 100%인 구성 항목 n개"""
    total = n * (n + 1) / 2
    return [{"label": f"항목{i}", "share": round(i / total * 100, 2)} for i in range(1, n + 1)]


def test_composition_switches_to_bars_past_six_parts() -> None:
    result = {"status": "ok", "indicator": "인구 구성", "unit": "%", "year": 2024}
    chart = charts.build({**result, "parts": _whole(charts.MAX_PARTS)})
    assert chart["type"] == "parts" and [r["label"] for r in chart["rows"]][0] == "항목1"
    chart = charts.build({**result, "parts": _whole(charts.MAX_PARTS + 1)})
    assert chart["type"] == "bar" and chart["rows"][0]["label"] == f"항목{charts.MAX_PARTS + 1}"


def test_pie_of_many_parts_groups_the_small_ones() -> None:
    result = {"status": "ok", "indicator": "가구원수별 가구", "unit": "%", "year": 2024}
    parts = [{**p, "count": i} for i, p in enumerate(_whole(9), 1)]
    chart = charts.build({**result, "parts": parts})
    assert "pie" in chart["views"] and len(chart["rows"]) == 9
    assert [r["label"] for r in chart["pie"]] == [*(f"항목{i}" for i in range(5, 10)), "그 밖 4개"]
    assert chart["pie"][-1]["count"] == 1 + 2 + 3 + 4
    assert abs(sum(r["value"] for r in chart["pie"]) - 100) < 0.1
    Chart(**chart)
    # 합이 100%가 아니면 전체를 나눈 것이 아니라 원그래프로 그리지 않는다
    part = charts.build({**result, "parts": parts[:8]})
    assert "pie" not in part["views"] and "pie" not in part


def test_many_parts_are_cut_to_fifteen_bars() -> None:
    """11/27 차트 점검: 구성 항목이 7개를 넘어 막대로 바뀌면 15개 제한이 없었다"""
    result = {"status": "ok", "indicator": "연령별 인구 구성", "unit": "%", "year": 2024}
    chart = charts.build({**result, "parts": _whole(charts.MAX_BARS)})
    assert len(chart["rows"]) == charts.MAX_BARS and chart["note"] is None
    chart = charts.build({**result, "parts": _whole(20)})
    assert chart["type"] == "bar" and len(chart["rows"]) == charts.MAX_BARS
    assert [r["label"] for r in chart["rows"]][:2] == ["항목20", "항목19"]
    assert chart["note"] == f"전체 20개 항목 중 비율이 큰 {charts.MAX_BARS}개만 그렸습니다."
    Chart(**chart)


def test_region_lines_are_crowded_only_past_six() -> None:
    region = {**BASE, "series": [{"year": 2022, "value": 1}, {"year": 2023, "value": 2}]}

    def lines(n: int) -> dict:
        split = [{**region, "region": f"지역{i}"} for i in range(n)]
        return charts.build({"status": "ok", "split_by": "region", "split": split})

    assert lines(charts.MAX_LINES)["crowded"] is False
    assert lines(charts.MAX_LINES + 1)["crowded"] is True


def test_view_fits_matches_what_the_screen_offers():
    line = {"type": "line", "series": ["서울", "부산"]}
    crowded_line = {"type": "line", "crowded": True}
    bar = {"type": "bar"}
    assert all(charts.view_fits(line, v) for v in ("line", "bar", "table"))
    assert not charts.view_fits(crowded_line, "bar")  # 선이 많으면 막대 보기가 없다
    assert charts.view_fits(crowded_line, "table")
    assert charts.view_fits(bar, "bar") and not charts.view_fits(bar, "line")
    # 구성비의 [차트] 버튼은 막대를 보낸다. 꺾은선을 보내 표 → 차트 저장이 409로 거절됐다
    parts = {"type": "parts"}
    assert charts.view_fits(parts, "bar") and charts.view_fits(parts, "table")
    assert not charts.view_fits(parts, "line")


def test_region_shares_summing_to_100_are_still_compared_not_composed() -> None:
    """지역마다 분모가 다른 비율은 합이 100%여도 구성비가 아니라 비교 막대다"""
    values = [{"region": "가", "value": 50.0}, {"region": "나", "value": 30.0},
              {"region": "다", "value": 20.0}]  # fmt: skip
    chart = charts.build({**BASE, "unit": "%", "year": 2024, "values": values})
    assert chart["type"] == "bar" and chart["category"] == "지역"
    assert [r["value"] for r in chart["rows"]] == [50.0, 30.0, 20.0]


def test_no_chart_for_a_failed_result_even_with_drawable_rows() -> None:
    series = [{"year": 2022, "value": 1.0}, {"year": 2023, "value": 2.0}]
    values = [{"region": "가", "value": 1.0}, {"region": "나", "value": 2.0}]
    for status in ("out_of_range", "missing_year", None):
        assert charts.build({**BASE, "status": status, "series": series}) is None
        assert charts.build({**BASE, "status": status, "values": values}) is None


def test_long_comparison_with_all_values_tied_keeps_the_regions_the_answer_names() -> None:
    from app.services import qa

    values = [{"region": f"지역{i}", "value": 1.0} for i in range(17)]
    result = {**BASE, "year": 2024, "values": values, "gap": 0, "gap_unit": BASE["unit"]}
    labels = [r["label"] for r in charts.build(result)["rows"]]
    assert "지역0과 지역16이 같습니다" in qa.summary(result)
    assert len(labels) == charts.MAX_BARS and {"지역0", "지역16"} <= set(labels)


def test_parts_not_summing_to_100_are_bars_not_a_split_bar() -> None:
    """화면의 나뉜 막대는 항목 합을 막대 전체로 놓는다: 합이 100%가 아니면 비율이 틀려 보인다
    ('상위 3개'만 고르면 30%인 항목이 막대 절반을 차지했다)"""
    result = {"status": "ok", "indicator": "가구 구성", "unit": "%", "year": 2024}
    top3 = [{"label": "가", "share": 30.0}, {"label": "나", "share": 20.0},
            {"label": "다", "share": 10.0}]  # fmt: skip
    chart = charts.build({**result, "parts": top3})
    assert chart["type"] == "bar" and [r["value"] for r in chart["rows"]] == [30.0, 20.0, 10.0]
    assert (
        chart["note"] == "항목 비율의 합이 60%로 100%가 아니어서 나뉜 막대 대신 막대로 그렸습니다."
    )
    overlap = [{"label": "가", "share": 70.0}, {"label": "나", "share": 60.0}]
    chart = charts.build({**result, "parts": overlap})
    assert chart["type"] == "bar" and "합이 130%로" in chart["note"]
    Chart(**chart)


def test_parts_rounding_off_100_stay_a_split_bar() -> None:
    result = {"status": "ok", "indicator": "인구 구성", "unit": "%", "year": 2024}
    rounded = [{"label": "가", "share": 33.33}, {"label": "나", "share": 33.33},
               {"label": "다", "share": 33.33}]  # fmt: skip
    chart = charts.build({**result, "parts": rounded})
    assert chart["type"] == "parts" and chart["note"] is None
    # 일부만 고르고 많기까지 하면 두 안내를 함께 단다
    many = [{"label": f"항목{i}", "share": 3.0} for i in range(20)]
    chart = charts.build({**result, "parts": many})
    assert chart["type"] == "bar" and len(chart["rows"]) == charts.MAX_BARS
    assert "합이 60%로" in chart["note"] and "20개 항목 중" in chart["note"]


def test_full_ranking_keeps_the_last_region_the_answer_names() -> None:
    """11/29 차트 점검: '시도별 고령인구 비율 비교' → 17곳 순위. 답은 '가장 낮은 곳은 세종'인데
    위에서 15개만 그려 세종이 없었다"""
    from app.services import qa

    ranking = [{"region": f"지역{i}", "value": 30 - i, "rank": i + 1} for i in range(17)]
    result = {**BASE, "year": 2024, "order": "높은 순", "level": "시도", "total_regions": 17,
              "ranking": ranking}  # fmt: skip
    assert "가장 낮은 곳은 지역16" in qa.summary(result)
    chart = charts.build(result)
    labels = [r["label"] for r in chart["rows"]]
    assert len(labels) == charts.MAX_BARS
    assert labels == [f"지역{i}" for i in range(charts.MAX_BARS - 1)] + ["지역16"]
    assert chart["note"] == "전체 17개 지역 중 위에서 14개와 마지막 17위만 그렸습니다."
    # 상위 N곳만 물었거나(답이 마지막을 말하지 않는다) 특정 지역 순위면 위에서 15개 그대로
    for other in ({"total_regions": 250}, {"target": {"region": "지역3", "rank": 4}}):
        labels = [r["label"] for r in charts.build({**result, **other})["rows"]]
        assert labels == [f"지역{i}" for i in range(charts.MAX_BARS)]


def test_ranking_keeps_the_asked_region_below_the_cut() -> None:
    """11/29 차트 점검: '세종은 시도 중 몇 위?' → 답은 '17위'인데 위에서 15개만 그려
    세종이 없었다"""
    from app.services import qa

    ranking = [{"region": f"지역{i}", "value": 30 - i, "rank": i + 1} for i in range(17)]
    target = {"region": "지역15", "rank": 16, "value": 15}
    result = {**BASE, "year": 2024, "order": "높은 순", "level": "시도", "total_regions": 17,
              "ranking": ranking, "target": target}  # fmt: skip
    assert "16위" in qa.summary(result)
    chart = charts.build(result)
    labels = [r["label"] for r in chart["rows"]]
    assert labels == [f"지역{i}" for i in range(charts.MAX_BARS - 1)] + ["지역15"]
    assert chart["note"] == "전체 17개 지역 중 위에서 14개와 지역15(16위)만 그렸습니다."
    # 물은 지역이 위 15개 안에 있으면 위에서 15개 그대로
    inside = {**result, "target": {"region": "지역5", "rank": 6, "value": 25}}
    assert charts.build(inside)["note"] == "전체 17개 지역 중 위에서 15개만 그렸습니다."
    # 값이 빠진 지역이 앞에 있어 물은 지역이 막대 15개 안으로 들어오면 두 번 넣지 않는다
    ranking[3]["value"] = None
    labels = [r["label"] for r in charts.build(result)["rows"]]
    assert len(labels) == charts.MAX_BARS == len(set(labels)) and labels[-1] == "지역15"


def test_region_year_pairs_draw_one_bar_each() -> None:
    parts = [
        {"status": "ok", "indicator": "총인구", "region": "서울특별시", "year": 2020,
         "value": 9668465, "unit": "명", "sex": "계"},
        {"status": "ok", "indicator": "총인구", "region": "부산광역시", "year": 2025,
         "value": 3241600, "unit": "명", "sex": "계"},
    ]  # fmt: skip
    chart = charts.build({"status": "ok", "split": parts, "split_by": "pair"})
    assert chart["type"] == "bar" and chart["unit"] == "명"
    assert [r["label"] for r in chart["rows"]] == ["2020년 서울특별시", "2025년 부산광역시"]
    # 월 기준 값은 막대 이름에도 그 시점 (연간 값과 섞여 보이지 않게)
    monthly = [parts[0], {**parts[1], "year": 2026, "as_of": "2026년 10월 말"}]
    chart = charts.build({"status": "ok", "split": monthly, "split_by": "pair"})
    assert [r["label"] for r in chart["rows"]] == ["2020년 서울특별시", "2026년 10월 말 부산광역시"]


def _measure(indicator: str, value, unit: str = "가구", **over) -> dict:
    return {"status": "ok", "indicator": indicator, "region": "전국", "year": 2020,
            "value": value, "unit": unit, "sex": "계", **over}  # fmt: skip


def test_indicators_with_the_same_unit_draw_one_bar_each() -> None:
    """지표마다 나눠 답한 값('개 보유 가구' · '고양이 보유 가구')도 단위가 같으면 지표별 막대로
    그린다: 표 · 그래프로 달라는 이어 묻기가 이 차트로 답한다"""
    parts = [_measure("개 보유 가구", 2423417), _measure("고양이 보유 가구", 717221)]
    chart = charts.build({"status": "ok", "split": parts, "split_by": "indicator"})
    assert chart["type"] == "bar" and chart["unit"] == "가구" and chart["category"] == "지표"
    assert [r["label"] for r in chart["rows"]] == ["개 보유 가구", "고양이 보유 가구"]
    assert chart["title"] == "2020년 전국"
    # 연도가 다르면 막대 이름에 연도를 붙인다
    other = [_measure("출생아 수", 1, "명"), _measure("사망자 수", 2, "명", year=2021)]
    chart = charts.build({"status": "ok", "split": other, "split_by": "indicator"})
    assert [r["label"] for r in chart["rows"]] == ["2020년 출생아 수", "2021년 사망자 수"]


def test_indicator_trends_with_the_same_unit_draw_one_line_each() -> None:
    def trend(name: str, values: list) -> dict:
        series = [{"year": 2023 + i, "value": v} for i, v in enumerate(values)]
        return _measure(name, values[-1], "명", series=series)

    parts = [trend("출생아 수", [230028, 238317]), trend("사망자 수", [352511, 358569])]
    chart = charts.build({"status": "ok", "split": parts, "split_by": "indicator"})
    assert chart["type"] == "line" and chart["series"] == ["출생아 수", "사망자 수"]
    assert [r["values"] for r in chart["rows"]] == [[230028, 352511], [238317, 358569]]


def test_indicator_charts_keep_each_measures_month_and_sex() -> None:
    parts = [
        _measure("출생아 수", 10, "명", as_of="2020년 1월", month_label="1월", sex="남"),
        _measure("사망자 수", 20, "명", as_of="2020년 2월", month_label="2월", sex="여"),
    ]
    result = {"status": "ok", "split": parts, "split_by": "indicator"}
    bars = charts.build(result)
    assert bars["title"] == "전국"
    assert bars["rows"] == [
        {"label": "2020년 1월 출생아 수 (남)", "value": 10},
        {"label": "2020년 2월 사망자 수 (여)", "value": 20},
    ]

    for part in parts:
        part["series"] = [{"year": y, "value": part["value"]} for y in (2019, 2020)]
    lines = charts.build(result)
    assert lines["title"] == "전국 2019~2020년"
    assert lines["series"] == ["출생아 수 1월 (남)", "사망자 수 2월 (여)"]
    assert lines["rows"][-1]["values"] == [10, 20]


def test_indicators_with_different_units_or_shapes_are_not_one_chart() -> None:
    """명과 %를 한 축에 놓지 않고, 값 하나와 추이를 한 그래프에 섞지 않는다"""
    mixed = [_measure("출생아 수", 1, "명"), _measure("고령인구 비율", 20.1, "%")]
    assert charts.build({"status": "ok", "split": mixed, "split_by": "indicator"}) is None
    series = [{"year": 2023, "value": 1}, {"year": 2024, "value": 2}]
    shapes = [_measure("출생아 수", 2, "명", series=series), _measure("사망자 수", 3, "명")]
    assert charts.build({"status": "ok", "split": shapes, "split_by": "indicator"}) is None


SIDO = ["서울특별시", "부산광역시", "대구광역시", "인천광역시", "광주광역시"]


def test_views_follow_chart_type() -> None:
    series = [{"year": 2022, "value": 1.0}, {"year": 2023, "value": 2.0}]
    line = charts.build({**BASE, "series": series})
    assert line["views"] == ["line", "bar", "change", "table"]
    crowded = {"type": "line", "series": [str(i) for i in range(charts.MAX_LINES + 1)]}
    assert charts.views(crowded) == ["line", "change", "table"]
    assert charts.views({"type": "parts"}) == ["bar", "pie", "table"]
    assert charts.views({"type": "scatter"}) == ["scatter", "table"]
    # 예전에 저장한 차트(views · map 없음)도 같은 기준으로 본다
    assert charts.view_fits({"type": "bar"}, "bar") and not charts.view_fits({"type": "bar"}, "map")
    assert charts.default_view({"type": "parts"}) == "bar"
    Chart(**line)


def test_region_bars_carry_all_regions_for_the_map() -> None:
    items = [{"region": "전국", "value": 100.0}] + [
        {"region": f"경기도 {i}시", "value": float(i)} for i in range(charts.MAX_BARS + 5)
    ]
    chart = charts.build({**BASE, "year": 2024, "values": items})
    assert len(chart["rows"]) == charts.MAX_BARS  # 막대는 자른다
    assert chart["map"]["level"] == "시군구"
    assert len(chart["map"]["rows"]) == charts.MAX_BARS + 5  # 지도는 전국을 빼고 모두
    assert chart["views"] == ["bar", "map", "table"]
    Chart(**chart)
    sido = charts.build({**BASE, "values": [{"region": r, "value": 1.0} for r in SIDO]})
    assert sido["map"]["level"] == "시도"


def test_map_needs_region_names_of_one_level() -> None:
    assert charts.map_level(SIDO) == "시도"
    assert charts.map_level(["서울특별시 종로구", "세종특별자치시", "경기도 수원시"]) == "시군구"
    assert charts.map_level(["서울특별시", "부산광역시"]) is None  # 너무 적다
    assert charts.map_level([*SIDO, "서울특별시 종로구"]) is None  # 수준이 섞임
    assert charts.map_level(["2020년", "2021년", "2022년"]) is None
    assert charts.map_level(["경기도 수원시 장안구", "경기도 성남시", "경기도 고양시"]) is None
    years = charts.build(
        {**BASE, "values": [{"region": f"{y}년", "value": 1.0} for y in (1, 2, 3)]}
    )
    assert "map" not in years and years["views"] == ["bar", "table"]


def _by_region(name: str, unit: str, values: list[float]) -> dict:
    items = [{"region": r, "value": v} for r, v in zip(SIDO, values, strict=False)]
    return {"status": "ok", "indicator": name, "unit": unit, "year": 2024, "values": items}


def test_two_indicators_over_regions_are_a_scatter() -> None:
    split = [
        _by_region("고령인구 비율", "%", [19.4, 23.9, 20.1, 17.5, 15.8]),
        _by_region("합계출산율", "가임여성 1명당 명", [0.58, 0.68, 0.75, 0.76, 0.79]),
    ]
    chart = charts.build({"status": "ok", "split": split, "split_by": "indicator"})
    assert chart["type"] == "scatter" and chart["views"] == ["scatter", "table"]
    assert chart["series"] == ["고령인구 비율", "합계출산율"]
    assert chart["units"] == ["%", "가임여성 1명당 명"]
    assert chart["rows"][0] == {"label": "서울특별시", "value": None, "values": [19.4, 0.58]}
    assert chart["title"] == "2024년 고령인구 비율 · 합계출산율"
    Chart(**chart)
    # 함께 값이 있는 지역이 적으면 점으로 그리지 않는다
    few = [_by_region("가", "%", [1.0, 2.0, 3.0]), _by_region("나", "%", [1.0, 2.0, 3.0])]
    assert charts.build({"status": "ok", "split": few, "split_by": "indicator"}) is None


def _by_sex(men: dict, women: dict, **both) -> dict:
    """남녀로 나눠 계산한 결과 (qa.figures._combine)"""
    base = {"status": "ok", "indicator": "총인구", "unit": "명", "kind": "count", **both}
    return {"status": "ok", "split": [{**base, "sex": "남", **men}, {**base, "sex": "여", **women}]}


def _ranked(**values) -> dict:
    return {"ranking": [{"region": r, "value": v} for r, v in values.items()]}


def test_region_values_by_sex_are_paired_bars_that_can_stack() -> None:
    men, women = _ranked(경기도=69, 서울특별시=44), _ranked(경기도=68, 서울특별시=48)
    chart = charts.build(_by_sex(men, women, year=2025))
    assert chart["type"] == "group" and chart["series"] == ["남자", "여자"]
    assert chart["title"] == "2025년 총인구 (남자·여자)"
    assert chart["rows"][0] == {"label": "경기도", "value": 137, "values": [69, 68]}
    assert chart["views"] == ["bar", "stack", "table"]
    Chart(**chart)


def test_paired_bars_follow_the_asked_order() -> None:
    men, women = _ranked(세종=1, 제주=3), _ranked(제주=2, 세종=2)
    chart = charts.build(_by_sex(men, women, year=2025, order="낮은 순"))
    assert [r["label"] for r in chart["rows"]] == ["세종", "제주"]


def test_rates_and_couple_counts_by_sex_do_not_stack() -> None:
    """비율은 더할 수 없고, 혼인 · 이혼 '건'의 남편 쪽과 아내 쪽은 같은 건이다"""
    men, women = _ranked(부산=20.1, 서울=18.7), _ranked(부산=27.6, 서울=21.9)
    for both in ({"unit": "%", "kind": "ratio"}, {"unit": "건"}):
        chart = charts.build(_by_sex(men, women, year=2025, **both))
        assert chart["type"] == "group" and chart["views"] == ["bar", "table"]
        assert all(r["value"] is None for r in chart["rows"])


def test_indicator_without_a_total_names_the_couple() -> None:
    men = {"indicator": "평균 초혼연령(남편)", "sex": "계", **_ranked(부산=34, 서울=34.2)}
    women = {"indicator": "평균 초혼연령(아내)", "sex": "계", **_ranked(부산=32, 서울=32.4)}
    chart = charts.build(_by_sex(men, women, unit="세", kind="value", year=2025))
    assert chart["series"] == ["남편", "아내"]
    assert chart["title"] == "2025년 평균 초혼연령 (남편·아내)"


def test_paired_bars_keep_each_sexs_highest_and_lowest_region() -> None:
    men = {f"지역{i}": 100 - i for i in range(30)}
    women = {f"지역{i}": 100 - i for i in range(30)} | {"지역25": 1000, "지역20": 1}
    chart = charts.build(_by_sex(_ranked(**men), _ranked(**women), year=2025))
    labels = [r["label"] for r in chart["rows"]]
    assert len(labels) == charts.MAX_PAIRS
    assert {"지역0", "지역29", "지역25", "지역20"} <= set(labels)
    assert "전체 30개 지역 중 17개만" in chart["note"]


def test_all_sidos_are_drawn_by_sex() -> None:
    sidos = {name: i + 1 for i, name in enumerate(sorted(charts.SIDO_NAMES)[:17])}
    chart = charts.build(_by_sex(_ranked(**sidos), _ranked(**sidos), year=2025))
    assert len(chart["rows"]) == 17 and not chart.get("note")


def test_top_lists_with_different_regions_are_not_paired() -> None:
    result = _by_sex(_ranked(경기=3, 서울=2), _ranked(경기=3, 부산=2), year=2025)
    assert charts.build(result) is None


def test_trend_by_sex_is_two_lines() -> None:
    def series(*values):
        return {"series": [{"year": 2020 + i, "value": v} for i, v in enumerate(values)]}

    chart = charts.build(_by_sex(series(5, 4), series(6, None), region="서울특별시"))
    assert chart["type"] == "line" and chart["series"] == ["남자", "여자"]
    assert [r["values"] for r in chart["rows"]] == [[5, 6], [4, None]]
    assert chart["title"] == "서울특별시 총인구 2020~2021년"


def test_one_value_per_sex_is_two_bars() -> None:
    chart = charts.build(_by_sex({"value": 44}, {"value": 48}, region="서울특별시", year=2025))
    assert chart["type"] == "bar" and chart["category"] == "성별"
    assert chart["rows"] == [{"label": "남자", "value": 44}, {"label": "여자", "value": 48}]


def _bands(*counts) -> dict:
    parts = [{"label": f"{i * 5}~{i * 5 + 4}세", "count": n} for i, n in enumerate(counts)]
    return {"by": "age", "parts": parts, "total": sum(counts)}


def test_age_bands_by_sex_are_a_population_pyramid() -> None:
    result = _by_sex(_bands(3, 4, 5), _bands(2, 4, 6), region="전국", year=2025)
    chart = charts.build(result)
    assert chart["type"] == "pyramid" and chart["category"] == "연령대"
    assert chart["title"] == "2025년 전국 연령대별 남녀 인구"
    assert chart["rows"][2] == {"label": "10~14세", "value": 11, "values": [5, 6]}
    assert chart["views"] == ["pyramid", "bar", "stack", "table"]
    Chart(**chart)


def test_split_that_is_not_by_sex_is_not_paired() -> None:
    result = _by_sex(_ranked(경기=3, 서울=2), _ranked(경기=3, 서울=2), year=2025)
    result["split"][1]["sex"] = "남"  # 같은 성별 두 묶음 (연령 구간으로 나눈 답)
    assert charts.build(result) is None


def _cells(op: str, *pairs, **kw) -> dict:
    cells = [{"label": label, "value": v} for label, v in pairs]
    return {
        "status": "ok",
        "indicator": "등록외국인 수",
        "region": "전국",
        "year": 2025,
        "unit": "명",
        "categories": cells,
        "parts_op": {"op": op, **kw},
    }


def test_ranked_cells_are_drawn_from_the_largest() -> None:
    chart = charts.build(_cells("rank", ("중국", 2), ("베트남", 5), ("몽골", 3)))
    assert chart["type"] == "bar"
    assert [r["label"] for r in chart["rows"]] == ["베트남", "몽골", "중국"]
    low = charts.build(_cells("rank", ("중국", 2), ("베트남", 5), low=True))
    assert [r["label"] for r in low["rows"]] == ["중국", "베트남"]


def test_age_bands_keep_their_order_in_a_ranking() -> None:
    chart = charts.build(_cells("rank", ("20~29세", 2), ("30~39세", 5), ("40~49세", 3)))
    assert [r["label"] for r in chart["rows"]] == ["20~29세", "30~39세", "40~49세"]
