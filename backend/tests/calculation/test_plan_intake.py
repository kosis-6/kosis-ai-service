from app.services.calculation.plans import plan_intake

TEAM_EXAMPLE = {
    "question": "부산은?",
    "relation": "followup",
    "resolved_question": "2024년 부산 인구총조사 기준 전체 인구 중 65세 이상 비율은?",
    "operation": "ratio",
    "conditions": {
        "indicator": {"value": "고령인구 비율", "source": "inherited"},
        "region": {"value": "부산광역시", "source": "explicit"},
        "year": {"value": 2024, "source": "inherited"},
        "survey": {"value": "인구총조사", "source": "inherited"},
        "sex": {"value": "계", "source": "default"},
        "numerator_age": {"value": {"min": 65, "max": None}, "source": "inherited"},
        "denominator_age": {"value": "전체 연령", "source": "inherited"},
    },
    "missing_conditions": [],
}


def a(**conditions):
    cond = {"indicator": {"value": "출생아 수", "source": "explicit"}}
    cond.update({k: {"value": v, "source": "explicit"} for k, v in conditions.items()})
    return {"question": "질문", "conditions": cond}


def test_team_example():
    out = plan_intake.from_a(TEAM_EXAMPLE)
    assert out["question"] == "2024년 부산 인구총조사 기준 전체 인구 중 65세 이상 비율은?"
    assert out["parsed"] == {
        "sex": "계",
        "indicator": "고령인구 비율",
        "regions": ["부산광역시"],
        "year": 2024,
        "ratio_ages": {"numerator_age": [65, None], "denominator_age": None},
        "asked": {"survey": "인구총조사"},
        "operation": "ratio",
    }
    assert out["targets"] == [
        {"span": "고령인구 비율", "dict": "고령인구 비율", "question": out["question"]}
    ]
    assert out["sources"]["region"] == "explicit"
    assert out["sources"]["sex"] == "default"
    assert out["missing"] == []


def test_ratio_ages_do_not_become_age_condition():
    assert "ages" not in plan_intake.from_a(TEAM_EXAMPLE)["parsed"]


def test_age_condition():
    assert plan_intake.from_a(a(age={"min": 20, "max": 29}))["parsed"]["ages"] == [[20, 29]]
    assert "ages" not in plan_intake.from_a(a(age="전체 연령"))["parsed"]


def test_sex_words():
    assert plan_intake.from_a(a(sex="남자"))["parsed"]["sex"] == "남"
    assert plan_intake.from_a(a(sex="여"))["parsed"]["sex"] == "여"
    assert plan_intake.from_a(a())["parsed"]["sex"] == "계"


def test_year_range_and_regions():
    parsed = plan_intake.from_a(a(year={"from": 2020, "to": 2024}, region=["부산", "대구"]))[
        "parsed"
    ]
    assert (parsed["start_year"], parsed["end_year"]) == (2020, 2024)
    assert parsed["regions"] == ["부산", "대구"]
    assert "year" not in parsed


def test_region_level_means_all_regions():
    parsed = plan_intake.from_a(a(region={"level": "시군구"}))["parsed"]
    assert (parsed["regions"], parsed["level"]) == ([], "시군구")


def test_indicator_outside_dictionary():
    target = plan_intake.from_a(a(indicator="외국인 유학생 전공"))["targets"][0]
    assert target["dict"] is None


def test_missing_conditions_pass_through():
    out = plan_intake.from_a({**a(), "missing_conditions": ["region"]})
    assert out["missing"] == ["region"]


def plan_of(**conditions):
    return plan_intake.single_plan(plan_intake.from_a(a(**conditions)))


def test_single_plan_is_one_get_step():
    assert plan_of(region="부산", year=2024) == {
        "steps": [{"op": "get", "indicator": 0, "regions": ["부산"], "years": ["2024"]}],
        "answer": {"step": 0},
    }


def test_single_plan_defaults_to_all_regions_and_latest():
    step = plan_of()["steps"][0]
    assert (step["regions"], step["years"]) == ("all", ["latest"])


def test_single_plan_year_range_and_sex():
    step = plan_of(year={"from": 2020, "to": 2022}, sex="여자")["steps"][0]
    assert step["years"] == ["2020", "2021", "2022"]
    assert step["sex"] == "여"


def test_single_plan_needs_indicator():
    assert plan_intake.single_plan({"targets": [], "parsed": {}}) is None


def test_missing_conditions_ask_back_instead_of_plan():
    intake = plan_intake.from_a({**a(indicator="출생아 수"), "missing_conditions": ["region"]})
    assert plan_intake.single_plan(intake) is None
    assert plan_intake.ask_back(intake) == {
        "status": "ask_back",
        "missing": ["region"],
        "question": "질문",
    }


def test_no_missing_conditions_means_no_ask_back():
    assert plan_intake.ask_back(plan_intake.from_a(TEAM_EXAMPLE)) is None


def share(indicator, num, den="전체 연령"):
    return plan_intake.from_a(a(indicator=indicator, numerator_age=num, denominator_age=den))


def test_age_band_population_share_uses_dictionary():
    out = share("80세 이상 인구 비율", {"min": 80, "max": None})
    assert out["targets"][0]["dict"] == "연령대 인구 비율"
    assert out["targets"][0]["span"] == "80세 이상 인구 비율"
    assert out["parsed"]["ages"] == [[80, None]]


def test_other_shares_stay_for_search():
    assert share("1인 가구 중 70세 이상 비율", {"min": 70})["targets"][0]["dict"] is None
    partial_den = share("80세 이상 인구 비율", {"min": 80}, {"min": 15, "max": None})
    assert partial_den["targets"][0]["dict"] is None
    assert "ages" not in partial_den["parsed"]
