from datetime import date

import pytest

from app.agent import plan as pl

TODAY = date(2026, 11, 12)


def _plan(indicators: list[dict], **shared) -> dict:
    return {"shared": shared, "indicators": indicators, "combine": {"op": "none"}}


def _ind(span: str, search: str | None = None, scope: str = "in", **override) -> dict:
    return {"span": span, "search": search or span, "scope": scope, "override": override}


def test_parse_broken_output_is_an_empty_plan() -> None:
    for content in ("", "지표는 두 개입니다", "[1, 2]", '{"indicators": "없음", "shared": null}'):
        p = pl.parse(content)
        assert (p["shared"], p["indicators"], p["combine"]) == ({}, [], {"op": "none"})
    assert pl.parse('{"indicators": [{"span": "혼인"}, "이혼"]}')["indicators"] == [
        {"span": "혼인"}
    ]


def test_invented_conditions_are_dropped() -> None:
    p = _plan(
        [_ind("혼인 건수", age="30대"), _ind("이혼 건수", sex="여")],
        year_from=2020,
        year_to=2020,
        sex="남",
    )
    dropped = pl.ground_plan("시도별 혼인 건수와 이혼 건수", p)
    assert p["shared"] == {}
    assert [i["override"] for i in p["indicators"]] == [{}, {}]
    assert {k for k, _ in dropped} == {"year_from", "year_to", "sex", "age"}


def test_non_age_words_in_age_go_back_to_the_search() -> None:
    """age 칸의 말이 나이가 아니면('강아지') age 에서 빼고 search 에 남긴다"""
    p = _plan(
        [
            _ind("강아지 키우는 집", "가구별 반려동물 보유 현황", age="강아지"),
            _ind("고양이 키우는 집", "고양이 가구별 반려동물 보유 현황", age="고양이"),
            _ind("30대 1인 가구", "연령별 1인 가구", age="30대"),
        ],
        age="반려동물",
    )
    dropped = pl.ground_plan("강아지나 고양이 키우는 집과 30대 1인 가구 반려동물", p)
    assert [i["override"] for i in p["indicators"]] == [{}, {}, {"age": "30대"}]
    assert [i["search"] for i in p["indicators"]] == [
        "강아지 가구별 반려동물 보유 현황",
        "고양이 가구별 반려동물 보유 현황",  # 이미 있으면 다시 붙이지 않는다
        "연령별 1인 가구",
    ]
    assert p["shared"] == {} and ("age", "강아지") in dropped


def test_conditions_the_question_states_are_kept() -> None:
    p = _plan([_ind("사망자 수", age="80세 이상")], year_from=2015, year_to=2025, sex="남")
    assert pl.ground_plan("2015~2025년 남성 80세 이상 사망자 수", p) == []
    assert p["shared"] == {"year_from": 2015, "year_to": 2025, "sex": "남"}
    p = _plan([_ind("노인 인구", age="65세 이상")])
    assert pl.ground_plan("시도별 노인 인구", p) == []


def test_relative_time_is_resolved_by_rule_not_by_the_llm() -> None:
    p = _plan([_ind("출생아 수")], year_from=2024, year_to=2024)
    fixes = pl.fix_periods_and_level("작년 출생아 수와 사망자 수", p, TODAY)
    assert (p["shared"]["year_from"], p["shared"]["year_to"]) == (2025, 2025)
    assert fixes[0][:2] == ("상대시점", "작년")


def test_each_indicator_takes_the_year_written_before_it() -> None:
    p = _plan([_ind("출생아 수"), _ind("사망자 수")], year_from=2020, year_to=2025)
    pl.fix_periods_and_level("2020년 출생아 수와 2025년 사망자 수", p, TODAY)
    years = [(i["override"]["year_from"], i["override"]["year_to"]) for i in p["indicators"]]
    assert years == [(2020, 2020), (2025, 2025)]
    assert "year_from" not in p["shared"]
    p = _plan([_ind("출생아 수"), _ind("사망자 수")], year_from=2020, year_to=2025)
    pl.fix_periods_and_level("2020년부터 2025년까지 출생아 수와 사망자 수", p, TODAY)
    assert (p["shared"]["year_from"], p["shared"]["year_to"]) == (2020, 2025)


def test_region_level_follows_the_question() -> None:
    p = _plan([_ind("혼인 건수")], region_level="시도")
    pl.fix_periods_and_level("시군구별 혼인 건수", p, TODAY)
    assert p["shared"]["region_level"] == "시군구"
    p = _plan([_ind("혼인 건수")], region_level="시군구")
    pl.fix_periods_and_level("혼인 건수와 이혼 건수", p, TODAY)
    assert "region_level" not in p["shared"]


def test_indicator_the_plan_missed_is_added() -> None:
    p = _plan([_ind("1인 가구 비율", "1인 가구")])
    fixes = pl.fix_indicators("서울의 1인 가구 비율, 노령화지수, 장애인 수", p)
    assert [i["span"] for i in p["indicators"]] == ["1인 가구 비율", "노령화지수", "장애인"]
    assert ("빠진 지표 추가", "장애인") in fixes


def test_population_indicator_marked_out_of_scope_comes_back() -> None:
    p = _plan(
        [_ind("고용률", "시도별 고용률", scope="out"), _ind("집값", "주택 가격", scope="out")]
    )
    pl.fix_indicators("고용률이 높은데 집값이 싼 지역", p)
    assert [i["scope"] for i in p["indicators"]] == ["out", "out"]
    p = _plan([_ind("청년 인구", "시도별 청년 인구", scope="out")])
    pl.fix_indicators("청년 인구", p)
    assert p["indicators"][0]["scope"] == "in"


def test_derived_indicator_gets_base_search_words() -> None:
    p = _plan([_ind("성비", "시도별 성비")])
    pl.fix_indicators("시도별 성비", p)
    assert p["indicators"][0]["search"] == "시도별 성비 성별 인구"


def test_whole_indicator_does_not_inherit_sex_and_age() -> None:
    p = _plan(
        [_ind("30대 남성 1인 가구", "연령별 1인 가구"), _ind("전체 출생아 수", "출생아 수")],
        sex="남",
        age="30대",
    )
    pl.fix_indicators("30대 남성 1인 가구와 전체 출생아 수", p)
    whole = p["indicators"][1]
    cond = pl.merged_conditions(p["shared"], whole["override"], whole.get("no_inherit") or ())
    assert cond == {}


def test_region_question_without_level_defaults_to_sido() -> None:
    p = _plan([_ind("혼인 건수"), _ind("이혼 건수")])
    fixes = pl.fix_indicators("혼인 건수보다 이혼 건수가 많은 지역", p)
    assert p["shared"]["region_level"] == "시도" and fixes[-1][0] == "지역 기본 시도"


def test_merged_conditions_prefers_the_indicator() -> None:
    shared = {"region_level": "시도", "year_from": 2015, "year_to": 2025, "sex": "없음"}
    assert pl.merged_conditions(shared, {"year_from": 2020, "year_to": 2020, "age": "30대"}) == {
        "region_level": "시도",
        "year_from": 2020,
        "year_to": 2020,
        "age": "30대",
    }


def test_render_makes_a_one_table_question() -> None:
    cond = {"region_level": "시군구", "year_from": 2015, "year_to": 2025, "sex": "남"}
    cond["age"] = "80세 이상"
    assert (
        pl.render({"search": "사망자 수"}, cond) == "2015~2025년 시군구별 80세 이상 남자 사망자 수"
    )
    assert pl.render({"search": "시도별 성별 인구"}, {"region_level": "시도", "sex": "남녀"}) == (
        "시도별 성별 인구"
    )


def test_correct_records_what_it_changed() -> None:
    p = _plan([_ind("혼인 건수", sex="여")], year_from=2019, year_to=2019)
    p = pl.correct("시도별 혼인 건수와 이혼 건수", p, TODAY)
    assert ("sex", "여") in p["_dropped"] and ("year_from", 2019) in p["_dropped"]
    assert ("빠진 지표 추가", "이혼 건수") in p["_fixed"]
    assert p["shared"] == {"region_level": "시도"}


def test_plan_prompt_follows_the_search_llm(monkeypatch) -> None:
    import asyncio

    from app.services.llm import search_llm
    from app.services.llm.hcx_client import ChatResult, HcxClient

    seen = []

    async def chat(self, model, messages, **options):
        seen.append(messages[0]["content"])
        return ChatResult(content="{}", finish_reason="stop")

    monkeypatch.setattr(HcxClient, "chat", chat)
    monkeypatch.setattr(search_llm.GemmaClient, "chat", chat)
    for name in ("hcx", "gemma"):
        monkeypatch.setattr(search_llm.get_settings(), "search_llm", name, raising=False)
        asyncio.run(pl.call("시도별 출생성비"))
    assert seen == [pl.SYSTEM, pl.SYSTEM_GEMMA]


def test_dict_name_strips_level_and_axis_words_but_never_matches_by_containment() -> None:
    # 재계획의 search 는 "시도별 노년부양비", "국적별 결혼이민자 수"처럼
    # 지역 단위 · 분류 축 말을 앞에 붙인다
    from app.agent import plan as planner

    assert planner.dict_name("시도별 노년부양비") == "노년부양비"
    assert planner.dict_name("국적별 결혼이민자 수") == "결혼이민자 수"
    assert planner.dict_name("출생아 수(출생순위별)") == "출생아 수"
    assert planner.dict_name("시도별 사망원인별 사망자수 (인구 10만명당 사망자수)") in (
        "사망자 수",
        "인구 10만 명당 사망률",
    )
    # 포함 매칭은 하지 않는다: 수식어가 붙어 뜻이 달라진 말은 사전에 붙이지 않는다
    assert planner.dict_name("등록외국인 결혼이민자 수") is None
    assert planner.dict_name("") is None and planner.dict_name(None) is None


def test_same_measure_split_by_year_becomes_one_indicator() -> None:
    """같은 측정을 연도만 달리해 나눈 지표('2016년 인구' · '2025년 인구')는 한 지표의 두 시점이다"""
    q = "2016년 대비 2025년 인구 증가율 상위 3개 시군구"
    p = {
        "shared": {"region_level": "시군구", "year_from": 2025, "year_to": 2025},
        "indicators": [
            {"span": "2016년 인구", "search": "시군구별 인구 현황", "scope": "in",
             "role": "measure", "override": {"year_from": 2016, "year_to": 2016}},
            {"span": "2025년 인구", "search": "시군구별 인구 현황", "scope": "in",
             "role": "measure"},
        ],
        "combine": {"op": "ratio", "num": "2025년 인구", "den": "2016년 인구"},
    }  # fmt: skip
    fixes = pl.merge_same_measure(q, p)
    assert len(p["indicators"]) == 1 and fixes
    one = p["indicators"][0]
    assert one["span"] == "인구" and (one["override"]["year_from"], one["override"]["year_to"]) == (
        2016,
        2025,
    )
    assert p["combine"]["op"] == "none"


@pytest.mark.parametrize(
    ("op", "phrase"),
    [
        ("ratio", "는 {second}의 몇 배인가요?"),
        ("sum", "와 {second}를 합산해줘"),
        ("diff", "와 {second}의 차이는?"),
    ],
)
def test_explicit_operation_preserves_two_years_of_the_same_measure(op, phrase) -> None:
    first, second = "2016년 출생아 수", "2025년 출생아 수"
    p = {
        "shared": {},
        "indicators": [
            {
                "span": span,
                "search": "출생아 수",
                "scope": "in",
                "role": "measure",
                "override": {"year_from": year, "year_to": year},
            }
            for span, year in ((first, 2016), (second, 2025))
        ],
        "combine": {"op": op, "num": first, "den": second},
    }
    corrected = pl.correct(first + phrase.format(second=second), p)
    assert corrected["combine"] == {"op": op, "num": first, "den": second}
    assert [i["override"]["year_from"] for i in corrected["indicators"]] == [2016, 2025]


def test_different_measures_or_conditions_are_not_merged() -> None:
    p = {
        "shared": {},
        "indicators": [
            {"span": "2016년 남자 인구", "search": "시군구별 인구", "scope": "in",
             "override": {"year_from": 2016, "year_to": 2016, "sex": "남"}},
            {"span": "2025년 인구", "search": "시군구별 인구", "scope": "in",
             "override": {"year_from": 2025, "year_to": 2025}},
            {"span": "출생아 수", "search": "시군구별 출생아 수", "scope": "in", "override": {}},
        ],
        "combine": {"op": "compare"},
    }  # fmt: skip
    assert pl.merge_same_measure("2016년 남자 인구와 2025년 인구, 출생아 수", p) == []
    assert len(p["indicators"]) == 3


def test_same_measure_split_by_region_scope_becomes_one_indicator() -> None:
    """'전국 고령인구 비율' · '시도별 고령인구 비율'은 같은 측정이다"""
    p = {
        "shared": {"region_level": "시도"},
        "indicators": [
            {"span": "전국 고령인구 비율", "search": "전국 고령인구 비율", "scope": "in"},
            {"span": "시도별 고령인구 비율", "search": "시도별 고령인구 비율", "scope": "in"},
        ],
        "combine": {"op": "compare"},
    }
    assert pl.merge_same_measure("고령인구 비율이 전국보다 높은 시도는?", p)
    assert [i["span"] for i in p["indicators"]] == ["고령인구 비율"]
    assert p["combine"]["op"] == "none"


def test_spans_naming_different_regions_are_not_merged() -> None:
    p = {
        "shared": {},
        "indicators": [
            {"span": "2020년 서울 인구", "search": "시도별 인구", "scope": "in",
             "override": {"year_from": 2020, "year_to": 2020}},
            {"span": "2025년 부산 인구", "search": "시도별 인구", "scope": "in",
             "override": {"year_from": 2025, "year_to": 2025}},
        ],
        "combine": {"op": "diff"},
    }  # fmt: skip
    assert pl.merge_same_measure("2020년 서울 인구와 2025년 부산 인구 차이", p) == []
    assert len(p["indicators"]) == 2


def _share_plan(num: str, den: str) -> dict:
    return {
        "shared": {},
        "indicators": [{"span": den, "search": den}, {"span": num, "search": num}],
        "combine": {"op": "ratio", "num": num, "den": den},
    }


def test_count_within_a_whole_is_not_a_ratio() -> None:
    p = _share_plan("월세로 사는 가구 수", "1인가구")
    assert pl.count_within_whole("2025년 1인가구 중 월세로 사는 가구 수", p)
    assert [i["span"] for i in p["indicators"]] == ["1인가구 중 월세로 사는 가구 수"]
    assert p["combine"]["op"] == "none"


@pytest.mark.parametrize(
    ("question", "num", "den"),
    [
        ("1인가구 중 월세로 사는 가구 비율", "월세로 사는 가구", "1인가구"),
        ("1인가구 중 월세로 사는 가구 수는 몇 %야?", "월세로 사는 가구 수", "1인가구"),
        ("월세로 사는 가구 수를 1인가구로 나눈 값", "월세로 사는 가구 수", "1인가구"),
        ("출생아 수와 사망자 수", "출생아 수", "사망자 수"),
    ],
)
def test_ratio_plan_is_kept_when_a_share_is_asked(question: str, num: str, den: str) -> None:
    p = _share_plan(num, den)
    assert pl.count_within_whole(question, p) == []
    assert p["combine"]["op"] == "ratio" and len(p["indicators"]) == 2


def _by_sex_plan(*spans: str, **combine) -> dict:
    sexes = {"남성": "남", "여성": "여"}
    inds = [
        {"span": x, "search": "성별 기타 외국인", "scope": "in", "role": "measure",
         "override": {"sex": sexes[x.split()[0]]} if x.split()[0] in sexes else {}}
        for x in spans
    ]  # fmt: skip
    return {"shared": {}, "indicators": inds, "combine": {"op": "none", **combine}}


def test_indicator_split_only_by_sex_becomes_one() -> None:
    q = "2024년 남녀 기타 외국인 수"
    p = pl.correct(q, _by_sex_plan("남성 기타 외국인", "여성 기타 외국인"))
    assert [i["span"] for i in p["indicators"]] == ["기타 외국인"]
    assert p["shared"]["sex"] == "남녀" and not p["indicators"][0]["override"].get("sex")


@pytest.mark.parametrize(
    ("question", "plan"),
    [
        ("남녀 유학생과 결혼이민자 수", _by_sex_plan("남성 유학생", "여성 결혼이민자")),
        ("미혼 남성과 미혼 여성", _by_sex_plan("남성 미혼", "여성 미혼")),
        ("남녀 기타 외국인 비율", _by_sex_plan("남성 기타 외국인", "여성 기타 외국인", op="ratio")),
    ],
)
def test_different_measures_by_sex_are_not_merged(question, plan) -> None:
    assert pl.merge_sexes(question, plan) == [] and len(plan["indicators"]) == 2


def test_tail_of_a_longer_span_is_not_a_missing_indicator() -> None:
    p = pl.correct("2024년 기타 외국인 수", _by_sex_plan("기타 외국인"))
    assert [i["span"] for i in p["indicators"]] == ["기타 외국인"]
    p = pl.correct("2024년 유학생과 외국인 수", _by_sex_plan("유학생"))
    assert [i["span"] for i in p["indicators"]] == ["유학생", "외국인 수"]
