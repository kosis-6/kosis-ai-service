import pytest

from app.services.calculation.plans import plan_binding
from app.services.statistics import lookup
from app.services.table_binding.dynamic.dynamic_schema import Dim

YEARS = {
    "DT_1B8000H": (1990, 2025),
    "DT_1B81A23": (2000, 2025),
    "INH_1B8000F_01": (1970, 2025),
    "DT_1B81A03": (2000, 2025),
    "DT_1IN1503": (2015, 2025),
}

KINDS = {
    "전국": ("00", "전국"),
    "부산": ("21", "시도"),
    "대구": ("22", "시도"),
    "해운대구": ("21090", "시군구"),
}

AGE_LABELS = (("000", "합계"), ("020", "15~19세"), ("025", "20~24세"), ("030", "25~29세"))

BIRTHS = {"span": "출생아 수", "dict": "출생아 수"}


@pytest.fixture(autouse=True)
def no_statistics_db(monkeypatch: pytest.MonkeyPatch) -> None:
    def resolve(spec, names, year):
        return [
            {"region_code": KINDS[n][0], "display": n, "kind": KINDS[n][1], "name": n}
            for n in names
        ]

    monkeypatch.setattr(lookup, "_item_years", lambda tbl, items: YEARS.get(tbl, (2000, 2025)))
    monkeypatch.setattr(lookup, "_resolve", resolve)
    monkeypatch.setattr(lookup, "_dim_labels", lambda tbl, dim: AGE_LABELS)
    monkeypatch.setattr(
        plan_binding.dynamic_schema,
        "schema",
        lambda tbl: ([Dim(0, "항목", {"T1": "계", "T2": "남아(명)", "T3": "여아(명)"})], 1, "시도"),
    )


def get(regions, years, **kw):
    return {"op": "get", "indicator": 0, "regions": regions, "years": years, **kw}


def bind(steps, targets=(BIRTHS,), **parsed):
    plan, log = plan_binding.bind_plan({"steps": steps}, list(targets), {"sex": "계", **parsed})
    return plan["steps"], log


def cell(step):
    return {k: step.get(k) for k in ("table", "item", "filters", "age_codes")}


BIRTH_CELL = {"table": "DT_1B8000H", "item": "T10", "filters": None, "age_codes": None}


def test_single_value():
    steps, _ = bind([get(["부산"], ["2024"])])
    assert cell(steps[0]) == BIRTH_CELL
    assert steps[0]["label"] == "출생아 수"
    assert steps[0]["bind"] == {"route": "dict"}


def test_trend_range():
    steps, _ = bind([get(["부산"], ["2020~2024"])])
    assert cell(steps[0]) == BIRTH_CELL


def test_difference_keeps_combine_step():
    combine = {"op": "combine", "a": 0, "b": 1, "how": "diff"}
    steps, log = bind([get(["부산"], ["2024"]), get(["대구"], ["2024"]), combine])
    assert [cell(s) for s in steps[:2]] == [BIRTH_CELL, BIRTH_CELL]
    assert steps[2] == combine
    assert [x["step"] for x in log] == [0, 1]


def test_rank_over_all_provinces_uses_level():
    steps, _ = bind([get("all", ["2024"]), {"op": "rank", "of": 0, "top": 3}], level="시도")
    assert cell(steps[0]) == BIRTH_CELL


def test_sex_cell_and_filters():
    steps, _ = bind([get(["해운대구"], ["2024"], sex="남")])
    assert cell(steps[0]) == {
        "table": "DT_1B81A03",
        "item": "T2",
        "filters": {"c2_id": "00"},
        "age_codes": None,
    }


def test_census_age_cells():
    population = {"span": "20대 인구", "dict": "총인구"}
    steps, _ = bind(
        [get(["부산"], ["2024"])],
        targets=[population],
        ages=[[20, 29]],
        asked={"survey": "인구총조사"},
    )
    assert (steps[0]["table"], steps[0]["item"]) == ("DT_1IN1503", "T00")
    assert steps[0]["age_codes"] == ["025", "030"]
    assert steps[0]["bind"] == {"route": "dict_alt"}


def test_latest_minus_years():
    steps, _ = bind([get(["부산"], ["latest-3", "latest"])])
    assert cell(steps[0]) == BIRTH_CELL


def test_latest_and_ranges_become_real_years():
    steps, _ = bind([get(["부산"], ["latest-1", "latest"]), get(["부산"], ["2020~2022"])])
    assert steps[0]["resolved_years"] == [2024, 2025]
    assert steps[1]["resolved_years"] == [2020, 2021, 2022]
    assert steps[0]["years"] == ["latest-1", "latest"]


def test_indicator_outside_dictionary_goes_search():
    outside = {"span": "외국인 유학생 전공", "dict": None}
    steps, log = bind([get(["부산"], ["2024"])], targets=[outside])
    assert "table" not in steps[0]
    assert steps[0]["bind"] == {"route": "search", "reason": "not_in_dict"}
    assert log == [
        {"step": 0, "indicator": "외국인 유학생 전공", "route": "search",
         "reason": "not_in_dict", "table": None}
    ]  # fmt: skip


def test_year_out_of_range_goes_search_with_spans():
    steps, _ = bind([get(["부산"], ["1980"])])
    assert "table" not in steps[0]
    assert steps[0]["bind"]["route"] == "search"
    assert steps[0]["bind"]["reason"] == "out_of_range"
    assert (1990, 2025) in steps[0]["bind"]["spans"]


def test_original_plan_is_not_changed():
    plan = {"steps": [get(["부산"], ["2024"])], "answer": {"step": 0}}
    bound, _ = plan_binding.bind_plan(plan, [BIRTHS], {"sex": "계"})
    assert "table" not in plan["steps"][0]
    assert bound["answer"] == {"step": 0}


def test_dictionary_ratio_keeps_denominator():
    sex_ratio = {"span": "출생성비", "dict": "출생성비"}
    steps, _ = bind([get(["부산"], ["2024"])], targets=[sex_ratio])
    assert (steps[0]["table"], steps[0]["item"]) == ("DT_1B81A03", "T2")
    assert steps[0]["ratio"] == {
        "den_item": "T3",
        "den_filters": {"c2_id": "00"},
        "scale": 100,
        "num_label": "남아 출생아 수",
        "den_label": "여아 출생아 수",
        "part_unit": "명",
    }


def test_ratio_with_own_denominator_filters():
    third = {"span": "셋째 이상 출생아 비중", "dict": "셋째 이상 출생아 비중"}
    steps, _ = bind([get(["부산"], ["2024"])], targets=[third])
    assert steps[0]["filters"]["c3_id"] == ["03", "04", "05", "06", "07", "08"]
    assert steps[0]["ratio"]["den_item"] == "T1"
    assert steps[0]["ratio"]["den_filters"] == {"c2_id": "00", "c3_id": "00"}
    assert steps[0]["ratio"]["num_label"] == "셋째 이상 출생아 수"
    assert steps[0]["ratio"]["den_label"] == "전체 출생아 수"
    assert "part_unit" not in steps[0]["ratio"]


def test_count_indicator_has_no_ratio():
    steps, _ = bind([get(["부산"], ["2024"])])
    assert "ratio" not in steps[0]


def test_population_indicator_gets_name_and_latest_year(monkeypatch: pytest.MonkeyPatch):
    asked = []

    def latest(names, sex="계"):
        asked.append((names, sex))
        return 2025

    monkeypatch.setattr(plan_binding.indicators, "latest_year", latest)
    older = {"span": "고령인구 비율", "dict": "고령인구 비율"}
    steps, _ = bind([get(["부산"], ["latest"])], targets=[older])
    assert steps[0]["bind"]["route"] == "dict_population"
    assert steps[0]["population"] == "고령인구 비율"
    assert steps[0]["resolved_years"] == [2025]
    assert asked == [(["부산"], "계")]
    assert "table" not in steps[0]


def test_population_indicator_keeps_asked_ages():
    total = {"span": "20대 인구", "dict": "총인구"}
    steps, _ = bind([get(["부산"], ["2024"])], targets=[total], ages=[[20, 29]])
    assert steps[0]["population"] == "총인구"
    assert steps[0]["ages"] == [[20, 29]]


def test_empty_name_labels_with_question():
    question = "2023년 서울 혼인 지속기간 20년 이상 이혼 건수"
    nameless = {"span": None, "dict": None, "question": question}
    steps, _ = bind([get(["서울"], ["2023"])], targets=[nameless])
    assert steps[0]["label"] == "혼인 지속기간 20년 이상 이혼 건수"


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("2020~2024년 부산의 출생아 수", "출생아 수"),
        ("2020년부터 2024년까지 대구 사망자 수", "사망자 수"),
        # 지역 데이터가 없으면 시도 이름만 알아 '해운대구' 안의 '대구'를 떼어 낸다
        pytest.param("해운대구 외국인 가구 수", "외국인 가구 수", marks=pytest.mark.needs_data),
    ],
)
def test_bare_label_drops_years_and_regions(text, label):
    assert plan_binding.bare_label(text) == label
