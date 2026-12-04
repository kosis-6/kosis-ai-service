import asyncio

import pytest

from app.schemas.ask import Chart
from app.services import qa
from app.services.presentation import charts
from app.services.retrieval import search
from app.services.retrieval import slots as search_slots
from app.services.statistics import indicators, lookup
from app.services.table_binding import cell_pick
from app.services.table_binding import dynamic_indicator as d

AGES = {
    "000": "합계",
    "024": "20세미만",
    "025": "20~24세",
    "030": "25~29세",
    "065": "60~64세",
    "070": "65~69세",
    "075": "70~74세",
    "080": "75~79세",
    "085": "80~84",
    "086": "85세이상",
}
ONE_PERSON = [
    d.Dim(0, "항목", {"T00": "1인가구", "T10": "남자", "T20": "여자"}),
    d.Dim(1, "행정구역별(시군구)", {"00": "전국", "11": "서울특별시"}),
    d.Dim(2, "연령별", AGES),
]
BASE = {"type": "value", "regions": ["서울"], "year": 2020, "sex": "계", "indicator": "1인 가구 수"}


@pytest.fixture(autouse=True)
def binding_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "binding_use", False)
    monkeypatch.setattr(get_settings(), "plan_cache", True)


@pytest.fixture(autouse=True)
def fake_table(monkeypatch: pytest.MonkeyPatch) -> dict:
    tables = {"DT_1PL1502": (ONE_PERSON, 1, "시군구")}
    units = {"DT_1PL1502": ("가구", True)}
    monkeypatch.setattr(d, "schema", lambda tbl_id: tables[tbl_id])
    monkeypatch.setattr(d, "_unit", lambda tbl_id, item, cells=None: units[tbl_id])
    monkeypatch.setattr(lookup, "_dim_labels", lambda tbl_id, dim: tuple(sorted(AGES.items())))
    monkeypatch.setattr(indicators, "_region_names", lambda: [])
    projection: set[str] = set()
    monkeypatch.setattr(d, "is_projection", lambda tbl_id: tbl_id in projection)
    monkeypatch.setattr(indicators, "_data_years", lambda: (2008, 2025))

    async def no_remember(*args):
        return None

    monkeypatch.setattr(d, "_remember", no_remember)
    rows = {"rows": [(1.0, 2.0), (3.0, 3.0)]}
    monkeypatch.setattr(d, "_part_rows", lambda *args: rows["rows"])
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: {"tbl_nm": "성 및 연령별 1인가구"})
    d.CHECKS.clear()
    return {"tables": tables, "units": units, "projection": projection, "rows": rows}


def build(question: str, **over) -> dict:
    spec, why = d.build("DT_1PL1502", question, {**BASE, **over})
    assert spec is not None, why
    return spec


def test_value_picks_item_by_name_and_totals_elsewhere() -> None:
    spec = build("2020년 서울 1인 가구 수")
    src = spec["sources"][0]
    assert spec["name"] == "1인 가구 수" and spec["unit"] == "가구" and spec["kind"] == "count"
    assert src["item_id"] == "T00" and src["level"] == "시군구"
    assert (src["age_dim"], src["age_total"], src["age_min"]) == ("c2", "000", 0)
    assert src["by_sex"] == {
        "계": {"item_id": "T00"},
        "남": {"item_id": "T10"},
        "여": {"item_id": "T20"},
    }
    # 1인 가구 수는 사전 지표(11/25, 가구원수별 가구 표)라 이 표는 '같은 통계의 다른 표'다
    assert spec["dynamic"] and d.OTHER_TABLE_NOTE == spec["note"]


def test_registration_population_rejects_a_census_candidate(monkeypatch) -> None:
    monkeypatch.setattr(indicators, "_survey_of", lambda tbl_id: "인구총조사")
    spec, reason = d.build("DT_1PN2002", "33~38세 미혼 등록외국인 수", BASE)
    assert spec is None and "집계 대상과 다른 조사" in reason


def test_observation_year_does_not_select_an_entry_cohort(monkeypatch, fake_table) -> None:
    table = "DT_ENTRY"
    title = "성, 연령 및 입국연도별 외국인 - 시도"
    dims = [d.Dim(0, "항목", {"TOTAL": "외국인 - 계", "Y24": "2024", "Y25": "2025"})]
    fake_table["tables"][table] = (dims, None, "전국")
    fake_table["units"][table] = ("명", True)
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: {"tbl_nm": title})
    parsed = {**BASE, "indicator": "외국인 수", "regions": [], "year": 2025}
    spec, reason = d.build(table, "2025년 외국인은 몇 명?", parsed, {0: "Y25"})
    assert spec is not None, reason
    assert spec["sources"][0]["item_id"] == "TOTAL"
    spec, reason = d.build(table, "2025년에 입국한 외국인은 몇 명?", parsed, {0: "Y25"})
    assert spec is not None, reason
    assert spec["sources"][0]["item_id"] == "Y25"
    # 입국연도를 이름에 남긴다: '2025년 서울 외국인 수'는 전체 외국인으로 읽힌다 (11/28)
    assert spec["name"] == "2025년 입국 외국인 수"
    q = "2025년 기준 외국인 중 입국연도가 2024년인 사람은?"
    spec, reason = d.build(table, q, parsed, {0: "Y24"})
    assert spec is not None, reason
    assert spec["sources"][0]["item_id"] == "Y24"
    assert spec["name"] == "2024년 입국 외국인 수"
    q = "2025년 기준 외국인 중 2024년에 입국한 사람은?"
    slots = {"conditions": {"classes": ["입국연도"], "items": ["2024년"]}}
    spec, reason = d.build(table, q, parsed, slots=slots)
    assert spec is not None, reason
    assert spec["sources"][0]["item_id"] == "Y24"
    assert spec["name"] == "2024년 입국 외국인 수"
    spec, reason = d.build(table, q, parsed, {0: "TOTAL"}, slots)
    assert spec is not None, reason
    assert spec["sources"][0]["item_id"] == "Y24"

    monkeypatch.setattr(lookup, "_table", lambda tbl_id: {"tbl_nm": "외국인 - 시도"})
    spec, reason = d.build(table, q, parsed, {0: "TOTAL"})
    assert spec is None and "입국연도 조건" in reason


def test_ratio_of_sex_within_table() -> None:
    spec = build("서울 1인 가구 중 여성 비율", indicator="1인 가구 중 여성 비율", sex="여")
    src = spec["sources"][0]
    assert spec["kind"] == "ratio" and spec["unit"] == "%"
    assert (src["item_id"], src["den_item_id"]) == ("T20", "T00")
    assert "by_sex" not in src and spec["fixed"] == {"sex": "여", "ages": None}
    assert spec["formula"] == "여자 ÷ 1인가구 × 100"


def test_ratio_of_age_band_puts_ages_in_filters() -> None:
    spec = build(
        "서울 1인 가구 중 70세 이상 비율", indicator="70세 이상 1인 가구 비율", ages=[[70, None]]
    )
    src = spec["sources"][0]
    assert src["filters"]["c2_id"] == ["075", "080", "085", "086"]
    assert src["den_filters"]["c2_id"] == "000" and src["den_item_id"] == "T00"
    assert "age_dim" not in src and spec["ages_in_filters"]


def test_age_ratio_uses_population_sex_on_both_sides() -> None:
    spec = build("서울 여성 1인 가구 중 70세 이상 비율", sex="여", ages=[[70, None]])
    src = spec["sources"][0]
    assert (src["item_id"], src["den_item_id"]) == ("T20", "T20")
    assert src["filters"]["c2_id"] == ["075", "080", "085", "086"]
    assert src["den_filters"]["c2_id"] == "000"
    assert spec["name"].startswith("여성 ")


@pytest.mark.parametrize(
    ("asked_age", "expected"),
    [(85, "086")],
)
def test_age_ratio_uses_subgroup_as_denominator(asked_age, expected) -> None:
    spec = build(
        f"서울 70세 이상 여성 1인 가구 중 {asked_age}세 이상 비율",
        sex="여",
        ages=[[70, None], [asked_age, None]],
    )
    src = spec["sources"][0]
    assert (src["item_id"], src["den_item_id"]) == ("T20", "T20")
    assert src["filters"]["c2_id"] == expected
    assert src["den_filters"]["c2_id"] == ["075", "080", "085", "086"]
    assert "÷ 70세 이상" in spec["formula"]


@pytest.mark.parametrize(("age", "lo"), [("70세 이상", 70), ("노인", 65)])
def test_sex_ratio_keeps_age_filter_on_both_sides(age, lo) -> None:
    spec = build(f"서울 {age} 1인 가구 중 여성 비율", sex="여", ages=[[lo, None]])
    src = spec["sources"][0]
    assert (src["item_id"], src["den_item_id"]) == ("T20", "T00")
    expected = ["075", "080", "085", "086"]
    if lo == 65:
        expected.insert(0, "070")
    assert src["filters"]["c2_id"] == src["den_filters"]["c2_id"] == expected


def test_composition_by_named_dimension() -> None:
    spec = build("서울 1인 가구 연령별 구성", type="composition")
    src = spec["sources"][0]
    assert spec["kind"] == "composition"
    assert (src["parts_dim"], src["parts_total"]) == ("c2", "000")
    assert "age_dim" not in src and spec["fixed"]["type"] == "composition"


def test_refuses_when_no_cell_matches_the_question() -> None:
    spec, why = d.build("DT_1PL1502", "서울 통근 인구", BASE)
    assert spec is None and why == "질문의 말과 맞는 칸이 없음"


def test_two_matching_cells_fall_back_to_the_total_with_a_note(fake_table: dict) -> None:
    # 11/26 세진: 칸을 못 정해도 사용자에게 묻지 않는다. 합계 칸으로 답하고 그렇게 했다고 안내
    stay = d.Dim(3, "거주기간별", {"0": "계", "1": "1년미만", "2": "1~5년", "3": "6~10년"})
    fake_table["tables"]["DT_1PL1502"] = ([*ONE_PERSON, stay], 1, "시군구")
    spec, why = d.build("DT_1PL1502", "서울 1년미만과 1~5년 1인 가구", BASE)
    assert why is None and spec["sources"][0]["filters"]["c3_id"] == "0"
    assert "거주기간별: 계 (질문의 '1년미만 · 1~5년' 중 하나를 정하지 못해 합계)" in spec["note"]
    assert spec["settled"] == [
        {
            "dim_no": 3,
            "col": "c3_id",
            "dim_name": "거주기간별",
            "chosen": "0",
            "options": [["1", "1년미만"], ["2", "1~5년"]],
        }
    ]
    spec, _ = d.build("DT_1PL1502", "서울 1년미만과 1~5년 1인 가구", BASE, {3: "2"})
    assert spec["sources"][0]["filters"]["c3_id"] == "2"


def test_dimension_without_total_is_not_asked_but_refused(fake_table: dict) -> None:
    stay = d.Dim(3, "거주기간별", {"1": "1년 미만", "2": "1~5년"})
    fake_table["tables"]["DT_1PL1502"] = ([*ONE_PERSON, stay], 1, "시군구")
    spec, why = d.build("DT_1PL1502", "서울 1인 가구 수", BASE)
    assert spec is None and why == "거주기간별에서 칸을 고르지 못함 (후보: 1년 미만, 1~5년)"


def test_too_many_cells_are_not_asked(fake_table: dict) -> None:
    many = d.Dim(3, "업종별", {str(i): f"업종{i}" for i in range(d.MAX_ASK_OPTIONS + 1)})
    fake_table["tables"]["DT_1PL1502"] = ([*ONE_PERSON, many], 1, "시군구")
    spec, why = d.build("DT_1PL1502", "서울 1인 가구 수", BASE)
    assert spec is None and why == "업종별에서 칸을 고르지 못함"


def test_no_match_is_not_asked(fake_table: dict) -> None:
    stay = d.Dim(3, "거주기간별", {"1": "1년 미만", "2": "1~5년"})
    fake_table["tables"]["DT_1PL1502"] = ([*ONE_PERSON, stay], 1, "시군구")
    spec, why = d.build("DT_1PL1502", "서울 통근 인구", BASE)
    assert spec is None and why == "질문의 말과 맞는 칸이 없음"


def test_refuses_sex_when_table_has_none(fake_table: dict) -> None:
    dims = [d.Dim(0, "항목", {"A": "2인", "B": "3인"}), ONE_PERSON[1]]
    fake_table["tables"]["DT_1PL1502"] = (dims, 1, "시도")
    spec, why = d.build("DT_1PL1502", "서울 여자 2인 가구", {**BASE, "sex": "여"})
    assert spec is None and why == "표에 성별 구분이 없음"


def test_fractional_values_are_not_counts(fake_table: dict) -> None:
    dims = [d.Dim(0, "항목", {"A": "평균 가구원 수", "B": "가구"}), ONE_PERSON[1]]
    fake_table["tables"]["DT_1PL1502"] = (dims, 1, "시도")
    fake_table["units"]["DT_1PL1502"] = ("명", False)
    spec = build("2020년 전국 평균 가구원 수", indicator="평균 가구원 수")
    assert spec["kind"] == "value" and spec["name"] == "평균 가구원 수"


@pytest.mark.parametrize("term", ["2020년 서울", "전국 1인 가구 수"])
def test_name_ignores_terms_with_years_or_regions(monkeypatch, term: str) -> None:
    monkeypatch.setattr(indicators, "find_regions", lambda text: ["전국"] if "전국" in text else [])
    spec = build("2020년 서울 1인 가구 수", indicator=term, term=term)
    assert spec["name"] == "1인가구 수"


def test_ratio_dictionary_name_is_not_given_to_a_count_cell(monkeypatch) -> None:
    """사전의 비율 지표 이름이 칸 이름을 품어도 고른 칸이 사람 수면 그 이름을 안 쓴다"""
    real = indicators.spec
    monkeypatch.setattr(
        indicators, "spec", lambda n: {"unit": "%"} if "비율" in str(n) else real(n)
    )
    spec = build("2020년 서울 1인 가구 어느 정도야", indicator="1인 가구 비율")
    assert spec["kind"] == "count" and spec["name"] == "1인가구 수"


def test_dynamic_spec_is_reused_only_when_fixed_conditions_match() -> None:
    spec = build("서울 1인 가구 중 여성 비율", indicator="1인 가구 중 여성 비율", sex="여")
    q = {"indicator": spec["name"], "sex": "여", "dynamic_spec": spec}
    assert qa._dynamic_fits(q)
    assert not qa._dynamic_fits({**q, "sex": "남"})
    assert not qa._dynamic_fits({**q, "indicator": "사망자 수"})
    plain = build("2020년 서울 1인 가구 수")
    assert qa._dynamic_fits({"indicator": plain["name"], "sex": "남", "dynamic_spec": plain})


def test_with_spec_uses_table_last_year_when_year_not_asked(monkeypatch) -> None:
    monkeypatch.setattr(lookup, "_years", lambda src: (2015, 2025))
    spec = build("서울 1인 가구 수")
    q = d._with_spec({**BASE, "year": None}, spec)
    assert q["year"] == 2025 and q["dynamic_spec"] is spec and q["unsupported"] is False
    ratio = build("서울 1인 가구 중 여성 비율", sex="여", type="composition")
    assert d._with_spec({**BASE, "sex": "여", "type": "composition"}, ratio)["type"] == "value"


def test_answer_tries_ranked_tables_that_meet_all_conditions(monkeypatch) -> None:
    tried = []

    async def fake_build(tbl_id, org_id, question, parsed, step, forced=None, slots=None):
        tried.append(tbl_id)
        return (None, "질문의 말과 맞는 칸이 없음") if tbl_id == "A" else (build(question), None)

    async def fake_answer(q, trace, question):
        return {"status": "ok", "result": {"status": "ok", "value": 1390701}, "parsed": q}

    monkeypatch.setattr(d, "_build", fake_build)
    monkeypatch.setattr(qa.service, "answer", fake_answer)
    recs = [
        {"tbl_id": "A", "checks": {"year": True}},
        {"tbl_id": "B", "checks": {"year": True, "sex": False}},
        {"tbl_id": "DT_1PL1502", "checks": {"year": True, "sex": True}},
    ]
    trace: dict = {}
    found = {"status": "ok", "recommendations": recs, "notice": "2020년 판 기준입니다"}
    res = asyncio.run(d.answer("2020년 서울 1인 가구 수", BASE, found, trace))
    assert tried == ["A", "DT_1PL1502"]
    skips = [step.get("skip", "") for step in trace["dynamic"]]
    assert skips[0] == "질문의 말과 맞는 칸이 없음" and skips[2] == ""
    assert skips[1] == "통계표 찾기 조건 불충족 (sex)"
    spec = res["parsed"]["dynamic_spec"]
    assert spec["name"] == "1인 가구 수" and spec["note"].endswith("2020년 판 기준입니다")
    for found in (
        {"status": "clarify"},
        {"status": "partial_match", "recommendations": recs[2:]},
        {"status": "ok", "recommendations": recs[2:], "together": [{"tbl_id": "B"}]},
    ):
        assert asyncio.run(d.answer("2020년 서울 1인 가구 수", BASE, found, {})) is None


@pytest.mark.parametrize(
    "over",
    [
        {"year": 2020},
        {"year": None},
        {"type": "trend", "year": None, "start_year": 2020, "end_year": 2040},
    ],
)
def test_projection_table_only_for_future_years(fake_table: dict, over: dict) -> None:
    fake_table["projection"].add("DT_1PL1502")
    spec, why = d.build("DT_1PL1502", "서울 1인 가구 수", {**BASE, **over})
    assert spec is None and why == "장래추계 표는 미래 연도를 물을 때만 씀"


def test_projection_table_for_future_year_and_not_reused_for_past(fake_table: dict) -> None:
    fake_table["projection"].add("DT_1PL1502")
    spec = build("2040년 서울 1인 가구 수", year=2040)
    assert spec["future_after"] == 2025 and d.PROJECTION_NOTE in spec["note"]
    q = {"indicator": spec["name"], "sex": "계", "year": 2040, "dynamic_spec": spec}
    assert qa._dynamic_fits(q)
    assert not qa._dynamic_fits({**q, "year": 2020})


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"status": "ok", "value": None}, False),
        ({"status": "ok", "series": [{"year": 2020, "value": None}]}, False),
        ({"status": "ok", "values": [{"region": "서울", "value": None}]}, False),
        ({"status": "ok", "value": 0}, True),
        (
            {"status": "ok", "series": [{"year": 2020, "value": None}, {"year": 2021, "value": 3}]},
            True,
        ),
        ({"status": "ok", "parts": [{"label": "20대", "count": 1}]}, True),
        ({"status": "ok", "split": [{"value": None}, {"value": 5}]}, True),
    ],
)
def test_has_values(result: dict, expected: bool) -> None:
    assert d.has_values(result) is expected


def test_answer_without_values_falls_back(monkeypatch) -> None:
    async def fake_build(tbl_id, org_id, question, parsed, step, forced=None, slots=None):
        return build(question), None

    async def fake_answer(q, trace, question):
        return {"status": "ok", "result": {"status": "ok", "value": None}, "parsed": q}

    monkeypatch.setattr(d, "_build", fake_build)
    monkeypatch.setattr(qa.service, "answer", fake_answer)
    trace: dict = {}
    found = {"status": "ok", "recommendations": [{"tbl_id": "A"}]}
    assert asyncio.run(d.answer("2020년 서울 1인 가구 수", BASE, found, trace)) is None
    assert trace["dynamic"][0]["skip"] == "값이 없음 (비공개·결측)"


def test_answer_does_not_ask_when_no_table_computes(fake_table: dict, monkeypatch) -> None:
    stay = d.Dim(3, "거주기간별", {"1": "1년 미만", "2": "1~5년"})
    fake_table["tables"]["DT_1PL1502"] = ([*ONE_PERSON, stay], 1, "시군구")

    async def fake_build(tbl_id, org_id, question, parsed, step, forced=None, slots=None):
        return d.build(tbl_id, question, parsed, forced, slots)

    monkeypatch.setattr(d, "_build", fake_build)
    found = {"status": "ok", "recommendations": [{"tbl_id": "DT_1PL1502", "tbl_nm": "1인가구"}]}
    trace: dict = {}
    # 11/26 세진: 칸을 못 정해도 사용자에게 묻지 않는다 → 표 안내로 (None)
    assert asyncio.run(d.answer("서울 1인 가구 수", BASE, found, trace)) is None
    assert "칸을 고르지 못함 (후보: 1년 미만, 1~5년)" in trace["dynamic"][0]["skip"]


def test_answer_choice_recomputes_with_picked_cell(fake_table: dict, monkeypatch) -> None:
    stay = d.Dim(3, "거주기간별", {"1": "1년 미만", "2": "1~5년"})
    fake_table["tables"]["DT_1PL1502"] = ([*ONE_PERSON, stay], 1, "시군구")
    seen = {}

    async def fake_build(tbl_id, org_id, question, parsed, step, forced=None, slots=None):
        return d.build(tbl_id, question, parsed, forced, slots)

    async def fake_answer(q, trace, question):
        seen["filters"] = q["dynamic_spec"]["sources"][0]["filters"]
        return {"status": "ok", "result": {"status": "ok", "value": 3}, "parsed": q}

    monkeypatch.setattr(d, "_build", fake_build)
    monkeypatch.setattr(qa.service, "answer", fake_answer)
    context = {"tbl_id": "DT_1PL1502", "dim_no": 3, "parsed": BASE, "forced": {}}
    res = asyncio.run(d.answer_choice("서울 1인 가구 수", context, "2", {}))
    assert res["status"] == "ok" and seen["filters"]["c3_id"] == "2"


@pytest.mark.parametrize(
    ("reply", "code"),
    [
        ("1~5년", "2"),
        ("1 ~ 5년", "2"),
        ("2번", "2"),
        ("1", "1"),
        ("1년 미만으로", "1"),
        ("몰라", None),
    ],
)
def test_pick_option(reply: str, code: str | None) -> None:
    c = {"options": ["1년 미만", "1~5년"], "context": {"codes": {"1년 미만": "1", "1~5년": "2"}}}
    assert d.pick_option(reply, c) == code


def test_projection_scenario_defaults_to_middle(fake_table: dict) -> None:
    scenario = d.Dim(3, "추계별", {"1": "중위 추계(기본)", "2": "고위 추계", "3": "저위 추계"})
    fake_table["tables"]["DT_1PL1502"] = ([*ONE_PERSON, scenario], 1, "시군구")
    fake_table["projection"].add("DT_1PL1502")
    spec = build("2040년 서울 1인 가구 수", year=2040)
    assert spec["sources"][0]["filters"]["c3_id"] == "1"
    assert "추계별: 중위 추계(기본)" in spec["note"]
    spec = build("2040년 서울 고위 추계 1인 가구 수", year=2040)
    assert spec["sources"][0]["filters"]["c3_id"] == "2"


def test_implied_age_word_is_ignored_when_table_has_no_age(fake_table: dict) -> None:
    items = d.Dim(0, "항목", {"A": "노년부양비", "B": "유소년부양비"})
    fake_table["tables"]["DT_1PL1502"] = ([items, ONE_PERSON[1]], 1, "시도")
    implied = {"ages": [[65, None]], "age_group": {"expr": "노년"}, "indicator": "노년부양비"}
    spec = build("2020년 서울 노년부양비", **implied)
    assert spec["sources"][0]["item_id"] == "A" and spec["ignore_ages"]
    spec, why = d.build("DT_1PL1502", "서울 65세 이상 노년부양비", {**BASE, "ages": [[65, None]]})
    assert spec is None and why == "표에 연령 구분이 없음"


@pytest.mark.parametrize(
    ("rows", "ok"),
    [
        ([(5.0, 10.0), (10.0, 10.0)], True),
        ([(5.0, 10.0), (11.0, 10.0)], False),
        ([(None, 10.0), (None, None)], False),
        ([(10.4, 10.0)], True),
    ],
)
def test_part_within_whole(fake_table: dict, rows, ok: bool) -> None:
    fake_table["rows"]["rows"] = rows
    src = {"table": "DT_1PL1502", "item_id": "T00"}
    assert (d.part_within_whole(src, "item_id", ["T20"], "T00") is None) is ok


@pytest.mark.parametrize(
    ("rows", "ok"),
    [
        # 표본 조사는 칸마다 반올림해 6칸의 합이 합계를 조금 넘는다
        ([(1002.0, 1000.0), (8244310.0, 8244308.0)], True),
        ([(1004.0, 1000.0)], False),
        # 남 · 여 · 계 행을 함께 더하면 더한 값만큼 어긋난다
        ([(1004.0, 1000.0, 21)], True),
        ([(1011.0, 1000.0, 21)], False),
        # 소수 값은 반올림 단위가 작아 그만큼 봐주지 않는다
        ([(102.4, 100.0)], False),
    ],
)
def test_sum_of_rounded_cells_may_pass_the_total_a_little(fake_table, rows, ok) -> None:
    fake_table["rows"]["rows"] = rows
    src = {"table": "DT_1PL1502", "item_id": "T00"}
    cells = ["T11", "T12", "T13", "T14", "T15", "T16"]
    assert (d.part_within_whole(src, "item_id", cells, "T00") is None) is ok


def test_ratio_refused_when_part_is_not_within_whole(fake_table: dict) -> None:
    fake_table["rows"]["rows"] = [(12.0, 10.0)]
    spec, why = d.build("DT_1PL1502", "서울 1인 가구 중 여성 비율", {**BASE, "sex": "여"})
    assert spec is None and "분자가 분모보다 큰" in why


def test_age_band_sum_refused_when_cells_overlap(fake_table: dict) -> None:
    fake_table["rows"]["rows"] = [(1200.0, 1000.0)]
    spec, why = d.build("DT_1PL1502", "서울 70세 이상 1인 가구 수", {**BASE, "ages": [[70, None]]})
    assert spec is None and "분자가 분모보다 큰" in why


def test_composition_refused_when_parts_exceed_total(fake_table: dict) -> None:
    fake_table["rows"]["rows"] = [(1500.0, 1000.0)]
    spec, why = d.build("DT_1PL1502", "서울 1인 가구 연령별 구성", {**BASE, "type": "composition"})
    assert spec is None


def test_check_fixes_other_dimensions_like_the_definition(monkeypatch) -> None:
    seen = {}

    def rows(tbl_id, col, num, den, fixed, item):
        seen.update(col=col, fixed=fixed, item=item)
        return [(1.0, 2.0)]

    monkeypatch.setattr(d, "_part_rows", rows)
    d.CHECKS.clear()
    src = {
        "table": "T",
        "item_id": "T00",
        "filters": {"c3_id": "1"},
        "age_dim": "c2",
        "age_total": "000",
    }
    assert d.part_within_whole(src, "item_id", ["T20"], "T00") is None
    assert seen == {"col": "item_id", "fixed": {"c3_id": "1", "c2_id": "000"}, "item": None}


@pytest.mark.parametrize(
    ("dim_name", "noted"),
    [
        ("거처의 종류별", False),
        ("국적별", False),
        ("특성별", True),
        ("조사구분", True),
    ],
)
def test_unspecified_dimension_total_policy(fake_table: dict, dim_name: str, noted: bool) -> None:
    extra = d.Dim(3, dim_name, {"0": "전체", "1": "가", "2": "나"})
    fake_table["tables"]["DT_1PL1502"] = ([*ONE_PERSON, extra], 1, "시군구")
    spec = build("2020년 서울 1인 가구 수")
    assert spec["sources"][0]["filters"]["c3_id"] == "0"
    assert (f"{dim_name}: 전체" in spec["note"]) is noted


def slots(items=(), classes=(), exclude=()) -> dict:
    cond = {"items": list(items), "classes": list(classes)}
    return {"conditions": cond, "exclude": list(exclude)}


@pytest.mark.parametrize(
    ("question", "over", "found", "why"),
    [
        ("서울 1인 가구 수", {}, slots(items=["1인가구"]), None),
        ("서울 미혼 1인 가구 수", {}, slots(items=["1인가구", "미혼"]), "'미혼'"),
        ("서울 70세 이상 1인 가구", {"ages": [[70, None]]}, slots(items=["70세 이상"]), None),
        ("서울 여자 1인 가구", {"sex": "여"}, slots(items=["여자"]), None),
        ("귀화자 빼고 1인 가구", {}, slots(exclude=["귀화자"]), "빼 달라는"),
        ("연령별 1인 가구 수", {}, slots(classes=["연령"]), "나눠 보기"),
        ("1인 가구 연령별 구성", {"type": "composition"}, slots(classes=["연령"]), None),
    ],
)
def test_conditions_must_be_reflected_in_cells(question, over, found, why) -> None:
    spec, reason = d.build("DT_1PL1502", question, {**BASE, **over}, None, found)
    if why is None:
        assert spec is not None, reason
    else:
        assert spec is None and why in reason


def test_implied_age_word_kept_out_when_not_in_cell(fake_table: dict) -> None:
    items = d.Dim(0, "항목", {"A": "1인가구", "B": "2인가구"})
    fake_table["tables"]["DT_1PL1502"] = ([items, ONE_PERSON[1]], 1, "시도")
    implied = {"ages": [[65, None]], "age_group": {"expr": "노인"}}
    spec, why = d.build("DT_1PL1502", "서울 노인 1인 가구 수", {**BASE, **implied})
    assert spec is None and why == "질문의 연령 조건을 표의 칸에 반영할 수 없음"


def weight_table(fake_table: dict) -> None:
    weight = d.Dim(
        3, "출생시 체중별", {"0": "계", "1": "2.5㎏미만", "2": "2.5 - 2.9㎏", "3": "3.0 - 3.4㎏"}
    )
    items = d.Dim(0, "항목", {"B": "출생"})
    fake_table["tables"]["DT_1PL1502"] = ([items, ONE_PERSON[1], weight], 1, "시도")


@pytest.mark.parametrize(
    ("question", "item"),
    [
        (
            "2025년 체중 3.2kg으로 태어난 아기는 몇 명이야?",
            "3.2kg",
        ),
        ("2025년 3.2 kg 출생", "3.2kg"),
    ],
)
def test_measure_condition_without_matching_band(
    fake_table: dict, question: str, item: str
) -> None:
    weight_table(fake_table)
    spec, miss = d.build("DT_1PL1502", question, {**BASE, "indicator": "출생아 수"})
    assert spec is None and isinstance(miss, d.BandMiss)
    assert miss.item == item and miss.dim_name == "출생시 체중별"
    assert miss.labels == ["2.5㎏미만", "2.5 - 2.9㎏", "3.0 - 3.4㎏"]


def test_year_is_not_a_measure_condition(fake_table: dict) -> None:
    weight_table(fake_table)
    assert d._band_miss(["2025년 출생"], fake_table["tables"]["DT_1PL1502"][0], 1) is None


def test_spoken_age_range_counts_as_age_condition() -> None:
    found = {"conditions": {"items": ["62살에서 67살 사이"], "classes": []}, "exclude": []}
    spec, why = d.build(
        "DT_1PL1502",
        "서울 62살에서 67살 사이 1인 가구 수",
        {**BASE, "ages": [[62, 67]]},
        None,
        found,
    )
    assert spec is not None, why


@pytest.mark.parametrize(
    ("key", "ages", "expected"),
    [
        ("item:62살 이상", [[62, 67]], True),
        ("item:62세 이상 67세 이하", [[62, 67]], True),
        ("class:연령", [[62, 67]], True),
        ("item:미혼", [[62, 67]], False),
        ("sex", [[62, 67]], False),
        ("item:62살 이상", None, False),
    ],
)
def test_age_check(key: str, ages, expected: bool) -> None:
    assert d._age_check(key, {"ages": ages}) is expected


def test_partial_match_with_only_age_failures_is_computed(monkeypatch) -> None:
    async def fake_build(tbl_id, org_id, question, parsed, step, forced=None, slots=None):
        return build(question, ages=[[62, 67]]), None

    async def fake_answer(q, trace, question):
        return {"status": "band_mismatch", "result": {"status": "band_mismatch"}, "parsed": q}

    monkeypatch.setattr(d, "_build", fake_build)
    monkeypatch.setattr(qa.service, "answer", fake_answer)
    age_only = {"year": True, "class:연령": True, "item:62살 이상": False}
    found = {"status": "partial_match", "recommendations": [{"tbl_id": "T", "checks": age_only}]}
    res = asyncio.run(
        d.answer("서울 62살에서 67살 사이 1인 가구 수", {**BASE, "ages": [[62, 67]]}, found, {})
    )
    assert res["status"] == "band_mismatch"
    other = {"year": True, "item:미혼": False}
    found = {"status": "partial_match", "recommendations": [{"tbl_id": "T", "checks": other}]}
    assert (
        asyncio.run(d.answer("서울 미혼 1인 가구", {**BASE, "ages": [[62, 67]]}, found, {})) is None
    )


def test_total_suffix_names_match_plain_words(fake_table: dict) -> None:
    items = d.Dim(0, "항목", {"A": "통근·통학-계", "B": "통학-계", "C": "통학-남자"})
    fake_table["tables"]["DT_1PL1502"] = ([items, ONE_PERSON[1]], 1, "시도")
    fake_table["units"]["DT_1PL1502"] = ("명", True)
    spec = build("2010년 전국 통학 인구는 몇 명이야?", indicator="통학 인구", term="통학 인구")
    assert spec["sources"][0]["item_id"] == "B" and spec["name"] == "통학 인구"


@pytest.mark.parametrize(
    ("term", "name"),
    [
        ("30대 미혼 인구", "미혼 인구"),
        ("62살에서 67살 사이 사망자 수", "사망자 수"),
        ("70세 이상 1인 가구 수", "1인 가구 수"),
        ("미혼 인구", "미혼 인구"),
    ],
)
def test_age_words_removed_from_name(term: str, name: str) -> None:
    assert d._without_age_words(term) == name


MODES = {
    "T": "통근·통학 인구(12세 이상)",
    "S": "단일 수단-계",
    "W": "걸어서",
    "C": "승용차 소형 승합차",
    "B": "자전거",
}
VALUES = {"T": 30.0, "S": 28.0, "W": 7.0, "C": 9.0, "B": 1.0}


@pytest.fixture
def commute(fake_table: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    items = d.Dim(0, "항목", MODES)
    kind = d.Dim(2, "통근·통학여부별", {"0": "계", "1": "통근", "2": "통학"})
    fake_table["tables"]["DT_1PL1502"] = ([items, ONE_PERSON[1], kind], 1, "시도")
    fake_table["units"]["DT_1PL1502"] = ("명", True)
    monkeypatch.setattr(
        lookup,
        "_table",
        lambda tbl_id: {"tbl_nm": "소요시간 및 이용 교통수단별 통근 통학 인구(12세 이상)-시군구"},
    )
    monkeypatch.setattr(lookup, "_years", lambda src: (2010, 2020))

    def value(spec, region, year, sex="계", ages=None):
        code = spec["sources"][0]["item_id"]
        base = {"status": "ok", "unit": "명", "region": "전국", "source": "출처", "basis": "기준"}
        return {**base, "value": VALUES[code], "tbl_id": "DT_1PL1502", "url": "u"}

    monkeypatch.setattr(lookup, "value", value)


def answer_for(question: str, **over) -> dict:
    p = {**BASE, "regions": [], "year": 2010, **over}
    spec, why = d.build("DT_1PL1502", question, p)
    assert spec is not None and spec.get("parts_op"), why
    return d.parts_answer(p, spec, question)


@pytest.mark.usefixtures("commute")
def test_sum_of_two_cells_and_all_leaves_means_total() -> None:
    res = answer_for("2010년 걸어서나 자전거로 출퇴근 통학한 사람은 몇 명이야?")
    assert res["answer"].startswith(
        "2010년 전국의 걸어서·자전거 통근 통학 인구는 합해서 8명입니다."
    )
    assert res["parsed"]["dynamic_spec"]["sources"][0]["filters"]["c2_id"] == "0"
    assert res["result"]["parts_op"]["op"] == "sum"


@pytest.mark.usefixtures("commute")
def test_list_shows_every_cell_and_drops_empty_same_name() -> None:
    # 11/30 S-40: '국적별 이혼 통계'는 목록으로 답한다 (가장 큰 칸 vs 가장 작은 칸 비교가 아님).
    # 이름이 같은 칸 둘 중 빈 쪽은 뺀다 (DT_1B85B21 '몽골' 1928 · 1929)
    q = "2010년 걸어서나 자전거로 출퇴근 통학한 사람은 몇 명이야?"
    p = {**BASE, "regions": [], "year": 2010}
    spec, why = d.build("DT_1PL1502", q, p)
    assert spec is not None, why
    VALUES["B2"] = None
    try:
        spec["parts_op"] = {
            **spec["parts_op"],
            "op": "list",
            "dim": "교통수단별",
            "codes": ["W", "B", "B2"],
            "labels": ["걸어서", "자전거", "자전거"],
        }
        res = d.parts_answer(p, spec, "교통수단별 통근 통학 인구")
    finally:
        del VALUES["B2"]
    assert res["answer"].startswith("2010년 전국의 교통수단별 통근 통학 인구는 다음과 같습니다.")
    assert "- 걸어서: 7명" in res["answer"] and "- 자전거: 1명" in res["answer"]
    assert "보다" not in res["answer"] and "자료 없음" not in res["answer"]
    # 대표 값은 두지 않는다 (#291 리뷰: 가장 큰 칸이 보고서에 칸 이름 없이 전체 값처럼 들어갔다)
    assert res["result"]["parts_op"]["op"] == "list" and res["result"]["value"] is None
    assert d.has_values(res["result"])
    assert [c["label"] for c in res["result"]["categories"]] == ["걸어서", "자전거"]


def test_spouse_question_on_one_side_table_says_which_side() -> None:
    # 11/30 S-40: '외국인 배우자'를 물었는데 아내 표로만 답했다 → 첫 줄에 밝히고 바꾼 조건으로
    from app.services.ask import ask_session
    from app.services.review import answer_judge

    s = d._spouse_side("외국인 배우자 국적별 이혼 통계", "외국인 아내의 국적별")
    assert s is not None and s["name"] == "배우자" and s["to"] == "외국인 아내"
    assert s["lead"] == (
        "이 통계표는 외국인 아내 기준이라 외국인 아내의 국적별로 답합니다. "
        "외국인 남편 기준은 따로 물어 주세요."
    )
    assert d._spouse_side("외국인 아내 국적별 이혼", "외국인 아내의 국적별") is None
    assert d._spouse_side("국적별 이혼 통계", "외국인 아내의 국적별") is None
    assert d._spouse_side("배우자 국적별 이혼", "국적별") is None
    s.pop("lead")
    res = {"result": {"status": "ok", "indicator": "이혼", "changed_condition": s}}
    assert "바꾼 조건: 배우자" in answer_judge.describe(res["result"])
    assert ask_session._disclosed_change(res, {"reason": "조건이 빠짐"})
    assert not ask_session._disclosed_change(res, {"reason": "계산이 빠짐"})


@pytest.mark.usefixtures("commute")
@pytest.mark.parametrize(
    "over",
    [{"regions": ["서울특별시", "부산광역시"]}, {"start_year": 2008, "end_year": 2010}],
)
def test_list_does_not_answer_for_many_regions_or_years(over) -> None:
    # #291 리뷰: 2020~2022년 · 서울 · 부산을 물었는데 첫 지역 · 한 해로 말없이 답했다
    q = "2010년 걸어서나 자전거로 출퇴근 통학한 사람은 몇 명이야?"
    p = {**BASE, "regions": [], "year": 2010}
    spec, why = d.build("DT_1PL1502", q, p)
    assert spec is not None, why
    spec["parts_op"] = {**spec["parts_op"], "op": "list", "dim": "교통수단별"}
    res = d.parts_answer({**p, **over}, spec, "교통수단별 통근 통학 인구")
    assert res["status"] == "unsupported"


def test_requested_sum_is_unavailable_when_a_cell_has_no_value(monkeypatch) -> None:
    spec = {
        "name": "통근 통학 인구",
        "sources": [{"filters": {}}],
        "parts_op": {
            "op": "sum",
            "col": "item_id",
            "dim": "통근수단",
            "codes": ["W", "B"],
            "labels": ["걸어서", "자전거"],
        },
    }

    def value(spec, region, year, sex):
        amount = 100 if spec["sources"][0]["item_id"] == "W" else None
        return {"status": "ok", "region": region, "value": amount, "unit": "명"}

    monkeypatch.setattr(lookup, "value", value)
    out = d.parts_answer(BASE, spec, "걸어서나 자전거로 통근한 인구 합계")
    assert out["status"] == "missing_data" and "value" not in out["result"]
    assert "자전거 자료가 없어" in out["answer"]
    assert not out["result"].get("suppressed")  # 표시 없는 빈 칸은 비공개라 하지 않는다


HOUSEHOLD = ["1세대가구_부부", "1세대가구_부부+미혼형제자매"]


def _hidden_parts(monkeypatch, op: str) -> dict:
    """둘째 칸이 비공개(X)인 칸 여럿 계산: lookup._sum 처럼 값 없는 칸의 표시를 남긴다"""

    def value(spec, region, year, sex):
        if spec["sources"][0]["item_id"] == "T12":
            lookup.EMPTY_FLAGS.get().append("X")
            return {"status": "ok", "region": region, "value": None, "unit": "명"}
        return {"status": "ok", "region": region, "value": 925, "unit": "명"}

    monkeypatch.setattr(lookup, "value", value)
    spec = {
        "name": "85세이상 인구",
        "sources": [{"filters": {}}],
        "parts_op": {"op": op, "col": "item_id", "dim": "세대구성별", "codes": ["T11", "T12"],
                     "labels": HOUSEHOLD},
    }  # fmt: skip
    return d.parts_answer({**BASE, "regions": ["부산광역시 금정구"]}, spec, "질문")


def test_sum_with_hidden_cell_says_suppressed_and_shows_published_cells(monkeypatch) -> None:
    # X 칸은 값을 감춘 칸이다: 나머지만 더한 값을 내지 않고, 비공개라 합을 못 낸다고 밝힌다
    out = _hidden_parts(monkeypatch, "sum")
    assert out["status"] == "missing_data" and out["result"]["suppressed"]
    assert "1세대가구_부부+미혼형제자매 칸은 값이 'X'로 표시되어" in out["answer"]
    assert out["result"]["visible"] == ["1세대가구_부부 925명"]
    assert out["result"]["hidden_cells"] == "세대구성별 1세대가구_부부+미혼형제자매"


def test_compare_with_hidden_side_says_it_cannot_compare(monkeypatch) -> None:
    out = _hidden_parts(monkeypatch, "compare")
    assert out["status"] == "ok"
    assert "값이 'X'(비밀보호로 비공개)라 비교할 수 없습니다" in out["answer"]
    assert "- 1세대가구_부부+미혼형제자매: 비공개(X)" in out["answer"]


def test_list_marks_hidden_cell_instead_of_no_data(monkeypatch) -> None:
    out = _hidden_parts(monkeypatch, "list")
    assert "- 1세대가구_부부+미혼형제자매: 비공개(X)" in out["answer"]
    assert "자료 없음" not in out["answer"]


def test_suppressed_step_keeps_reason_and_published_values(monkeypatch) -> None:
    monkeypatch.setattr(
        lookup,
        "_table",
        lambda t: {"tbl_nm": "성, 세대구성 및 연령별 고령자", "org_nm": "청", "basis": ""},
    )
    monkeypatch.setattr(d.indicators, "kosis_url", lambda t: "u")
    step = {
        "cells": "항목 85세이상",
        "hidden_cells": "세대구성별 가",
        "wider": "공표된 칸의 값: 나 3명.",
    }
    out = d._suppressed_from({}, "T", step)
    assert "질문한 조건의 칸 (세대구성별 가)은 값이 'X'로 표시되어" in out["answer"]
    assert out["result"]["guide"] == "공표된 칸의 값: 나 3명."
    out = d._suppressed_from({}, "T", {**step, "x_reason": "합을 못 냄."})
    assert out["result"]["reason"] == "합을 못 냄."
    plain = d._suppressed_from({}, "T", {"cells": "항목 가"})
    assert plain["result"]["guide"].startswith("대신 더 넓은 구분")


HOUSEHOLD_TYPES = d.Dim(3, "세대구성별", {
    "00": "계", "10": "1세대가구_계", "11": "1세대가구_부부", "12": "1세대가구_부부+미혼형제자매",
    "20": "2세대가구_계", "26": "2세대가구_부부+미혼자녀+부부미혼형제자매",
})  # fmt: skip
AGE_ITEMS = d.Dim(0, "항목", {"T061": "60세 이상 - 계", "T065": "60~64세", "T086": "85세이상"})


def test_wider_cell_is_group_total_then_axis_total_then_covering_age() -> None:
    assert d._wider_code(HOUSEHOLD_TYPES, "12") == ("10", 0)
    assert d._wider_code(HOUSEHOLD_TYPES, "10") == ("00", 1)
    assert d._wider_code(HOUSEHOLD_TYPES, "00") is None
    assert d._wider_code(AGE_ITEMS, "T086") == ("T061", 2)
    assert d._wider_code(d.Dim(0, "항목", {"A": "가", "B": "나"}), "A") is None


def test_wider_text_widens_one_condition_at_a_time(monkeypatch) -> None:
    region = d.Dim(1, "행정구역별(시군구)", {"21110": "금정구"})
    monkeypatch.setattr(d, "schema", lambda t: ([AGE_ITEMS, region, HOUSEHOLD_TYPES], 1, "시군구"))
    values = {("T086", "10"): 942, ("T061", "12"): 31}

    def value(spec, region, year, sex="계", ages=None):
        src = spec["sources"][0]
        got = values.get((src["item_id"], src["filters"]["c3_id"]))
        return {"status": "ok", "value": got, "unit": "명"}

    monkeypatch.setattr(lookup, "value", value)
    spec = {
        "unit": "명",
        "sources": [{"table": "T", "item_id": "T086", "filters": {"c3_id": "12"}}],
    }
    text = d.wider_text({"regions": ["부산광역시 금정구"], "year": 2025}, spec)
    assert text == (
        "다른 조건은 그대로 두고 구분 하나만 넓힌 값: "
        "1세대가구_계(세대구성별) 942명, 60세 이상 - 계(항목) 31명."
    )
    values.clear()
    assert d.wider_text({"regions": ["부산광역시 금정구"], "year": 2025}, spec) == ""


@pytest.mark.parametrize("suffix", ["를 제외한", "가 아닌", "(2.5kg 미만)을 제외한"])
def test_excluding_a_defined_band_selects_the_complement(fake_table, monkeypatch, suffix) -> None:
    weight_table(fake_table)
    dims, _, _ = fake_table["tables"]["DT_1PL1502"]
    dims[-1].codes["4"] = "3.5㎏이상"
    fake_table["units"]["DT_1PL1502"] = ("명", True)
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": "시도별 출생시 체중별 출생"})
    spec = build(f"2024년 저체중아{suffix} 출생아 수", indicator="출생아 수")
    assert spec["sources"][0]["filters"]["c3_id"] == ["2", "3", "4"]
    assert spec["sources"][0]["complete_dims"] == [3]
    assert "저체중아 제외(2.5kg 이상)" in spec["name"]


def test_excluding_a_defined_band_also_enforces_an_explicit_bound(fake_table, monkeypatch) -> None:
    weight_table(fake_table)
    dims, _, _ = fake_table["tables"]["DT_1PL1502"]
    dims[-1].codes["4"] = "3.5㎏이상"
    fake_table["units"]["DT_1PL1502"] = ("명", True)
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": "시도별 출생시 체중별 출생"})
    spec = build("2024년 저체중아를 제외한 3.5kg 이상 출생아 수", indicator="출생아 수")
    assert spec["sources"][0]["filters"]["c3_id"] == ["4"]
    assert spec["sources"][0]["complete_dims"] == [3]


@pytest.mark.parametrize("missing", ["2", "3", "4"])
def test_excluded_band_requires_cells_covering_the_whole_range(fake_table, monkeypatch, missing):
    weight_table(fake_table)
    dims, _, _ = fake_table["tables"]["DT_1PL1502"]
    codes = dims[-1].codes
    codes["4"] = "3.5㎏이상"
    codes.pop(missing)
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": "시도별 출생시 체중별 출생"})
    spec, why = d.build(
        "DT_1PL1502", "2024년 저체중아를 제외한 출생아 수", {**BASE, "indicator": "출생아 수"}
    )
    assert spec is None and "제외 조건" in why


@pytest.mark.usefixtures("commute")
def test_compare_two_cells() -> None:
    res = answer_for("2010년 걸어서 통근한 사람과 자전거로 한 사람 차이는?")
    assert "걸어서가 자전거보다 6명 많습니다 (7.0배)" in res["answer"]


@pytest.mark.usefixtures("commute")
def test_compare_with_one_value_is_that_value(monkeypatch) -> None:
    """견줄 값이 하나뿐이면 비교가 아니다 ('걸어서가 걸어서보다 0명 많습니다'가 되지 않게)"""
    monkeypatch.setitem(VALUES, "B", None)
    res = answer_for("2010년 걸어서 통근한 사람과 자전거로 한 사람 차이는?")
    assert res["answer"].startswith("2010년 전국의 걸어서는 7명입니다.")
    assert "보다" not in res["answer"].split("\n")[0]


@pytest.mark.usefixtures("commute")
def test_rank_within_classification_skips_totals() -> None:
    res = answer_for("2010년 가장 많이 이용한 교통수단 top2는?", type="other")
    assert "교통수단 가운데" in res["answer"]
    assert "가장 많은 2개는 승용차 소형 승합차(9명), 걸어서(7명)입니다" in res["answer"]


@pytest.mark.parametrize(
    ("question", "over", "shape"),
    [
        (
            "2010년 걸어서나 자전거로 출퇴근 통학한 사람은 몇 명이야?",
            {},
            "형태: 합계 — 걸어서, 자전거를 더한 값",
        ),
        (
            "2010년 걸어서 통근한 사람과 자전거로 한 사람 차이는?",
            {},
            "형태: 두 구분 비교 — 걸어서가 자전거보다 6명 많음, 7.0배",
        ),
        (
            "2010년 가장 많이 이용한 교통수단 top2는?",
            {"type": "other"},
            "구분별 순위 (값이 큰 순)",
        ),
    ],
)
@pytest.mark.usefixtures("commute")
def test_judge_summary_says_which_parts_calculation(question, over, shape) -> None:
    """구분 합 · 비교 · 순위 답을 판정이 '구분별 값'으로 보지 않는다 (11/27 거짓 거절 10건)"""
    from app.services.review import answer_judge

    res = answer_for(question, **over)
    text = answer_judge.describe(res["result"], res["parsed"])
    assert shape in text and "형태: 구분별 값" not in text


@pytest.mark.usefixtures("commute")
def test_sum_over_years_shows_the_period_not_one_year() -> None:
    from app.services.review import answer_judge

    res = answer_for(
        "2005~2010년 걸어서나 자전거로 출퇴근 통학한 사람은 모두 몇 명이야?",
        start_year=2005,
        end_year=2010,
    )
    text = answer_judge.describe(res["result"], res["parsed"])
    assert "기간: 2005~2010년의 값을 모두 더함" in text and "연도: 2010년" not in text


@pytest.mark.usefixtures("commute")
def test_region_rank_is_not_category_rank() -> None:
    p = {**BASE, "regions": [], "year": 2010, "type": "rank"}
    spec, _ = d.build("DT_1PL1502", "2010년 걸어서 통근한 사람이 가장 많은 시도는?", p)
    assert spec is None or not spec.get("parts_op")


@pytest.mark.parametrize(
    ("question", "op"),
    [
        ("걸어서나 자전거로", "sum"),
        ("걸어서와 자전거 합계", "sum"),
        ("걸어서와 자전거 차이", "compare"),
        ("주간 인구가 상주 인구보다 몇 배", "compare"),
        ("걸어서와 자전거", None),
        # 대상을 꾸미는 비교 말은 비율의 조건이다. '더 높은 지역 · 쪽'은 견주는 말이다
        ("지난해 초혼 부부 중 아내가 나이 더 많은 경우 비율은?", None),
        # 두 표 비율의 분자 질문은 '비율'이 없다: '더 많은 경우'는 그 경우를 센다
        ("2025년 초혼 부부 중 아내가 나이 더 많은 경우", None),
        ("남녀 중 더 많은 성별은?", "compare"),
        ("고령인구 비율이 더 높은 지역은?", "compare"),
        ("남자와 여자 중 어느 쪽 비율이 더 높아?", "compare"),
    ],
)
def test_multi_op(question: str, op) -> None:
    assert d._multi_op(question) == op


def test_set_code_keeps_sex_filter_of_separate_sex_dimension() -> None:
    by_sex = {"계": {"filters": {"c3_id": "0"}}, "남": {"filters": {"c3_id": "1"}}}
    spec = {"sources": [{"item_id": "T000", "by_sex": by_sex}], "parts_op": {"col": "item_id"}}
    assert d._set_code(spec, "item_id", "T101")["sources"][0]["by_sex"] == by_sex
    in_item = {"계": {"item_id": "T00"}, "여": {"item_id": "T20"}}
    spec = {"sources": [{"item_id": "T00", "by_sex": in_item}], "parts_op": {"col": "item_id"}}
    assert "by_sex" not in d._set_code(spec, "item_id", "T10")["sources"][0]


def _cand(tbl_id, rank, picked=False, checks=None, review=None, years=(2015, 2024), **over):
    return {
        "rank": rank,
        "tbl_id": tbl_id,
        "org_id": "101",
        "tbl_nm": f"{tbl_id} 표",
        "family_id": f"F{tbl_id}",
        "start_year": years[0],
        "end_year": years[1],
        "target": None,
        "sex": None,
        "source": "whole",
        "picked": picked,
        "review": review,
        "checks": checks if checks is not None else {},
        "editions": [],
        "members": [],
        "notes": [],
        **over,
    }


def _understanding(**over):
    u = {
        "conditions": {
            "region": None,
            "region_level": None,
            "year": 2020,
            "year_end": None,
            "sex": None,
            "items": [],
            "classes": [],
        },
        "age": None,
        "exclude": [],
        "target": None,
        "projection": False,
        "time_ref": None,
    }
    return {**u, **over}


def _found(cands, u=None, status="ok", combine=None, **over):
    target = {"span": None, "candidates": cands, "together": [], "conditions": {}}
    return {
        "status": status,
        "notice": None,
        "handoff": {
            "version": 1,
            "status": status,
            "understanding": u or _understanding(),
            "targets": [target],
            "combine": combine or {"op": "none", "note": None, "out_of_scope": []},
        },
        **over,
    }


@pytest.fixture
def computed(monkeypatch):
    state = {"fail": set(), "tried": []}

    async def fake_build(
        tbl_id, org_id, question, parsed, step, forced=None, slots=None, fetch_sem=None
    ):
        state["tried"].append(tbl_id)
        if tbl_id in state["fail"] and not forced:
            return None, "질문의 말과 맞는 칸이 없음"
        return d.build("DT_1PL1502", question, parsed, forced, slots)

    async def fake_answer(q, trace, question):
        return {"status": "ok", "result": {"status": "ok", "value": 1}, "parsed": q}

    async def no_offer(question, failures, alts):
        state["judged"] = [a["entry"]["tbl_id"] for a in alts]
        return {"action": "tables", "offers": [], "reason": "테스트"}, "gemma"

    from app.services.review import alternative

    monkeypatch.setattr(d, "_build", fake_build)
    monkeypatch.setattr(qa.service, "answer", fake_answer)
    monkeypatch.setattr(alternative, "judge", no_offer)
    return state


Q1 = "2020년 서울 1인 가구 수"


def test_handoff_tries_candidates_and_keeps_priority(computed) -> None:
    computed["fail"] = {"A"}
    cands = [
        _cand("A", 1, picked=True, checks={"year": True}, review={"match": "partial"}),
        _cand("B", 2, checks={"year": False}),
        _cand("C", 3, checks={}),
        _cand("D", 4, checks={"year": True}),
        _cand("E", 5, checks={"year": True}),
    ]
    trace: dict = {}
    res = asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), trace))
    assert res["status"] == "ok"
    assert trace["handoff"]["used"] == {"tbl_id": "D", "kind": "other"}
    assert sorted(computed["tried"]) == ["A", "D", "E"]
    skips = {s["tbl_id"]: s.get("skip") for s in trace["dynamic"]}
    assert skips["B"] == "통계표 찾기 조건 불충족 (year)"
    assert skips["C"] == "고른 표가 아닌데 확인한 조건이 없음"
    assert [s["tbl_id"] for s in trace["dynamic"]] == ["A", "B", "C", "D", "E"]


def test_handoff_does_not_use_other_tables_when_review_is_exact(computed) -> None:
    cands = [
        _cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"}),
        _cand("D", 2, checks={"year": True}),
    ]
    trace: dict = {}
    res = asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), trace))
    assert res["status"] == "ok" and trace["handoff"]["used"]["tbl_id"] == "A"
    assert computed["tried"] == ["A"]
    assert trace["dynamic"][1]["skip"] == d.EXACT_SKIP


@pytest.mark.parametrize("have_full_table", [True, False])
@pytest.mark.parametrize("use_handoff", [True, False])
@pytest.mark.parametrize(
    ("question", "kind", "ages"),
    [
        ("2020년 서울 1인 가구 중 70세 이상 비율은?", "value", [[70, None]]),
        ("2020년 서울 전체 1인 가구 수", "value", None),
        ("2020년 서울 전체 1인 가구 연령별 구성", "composition", None),
    ],
)
def test_requires_the_requested_population(
    computed, have_full_table, use_handoff, question, kind, ages
) -> None:
    q = {**BASE, "type": kind, "ages": ages}
    limited = _cand(
        "A",
        1,
        picked=True,
        checks={"year": True},
        review={"match": "exact"},
        tbl_nm="성별·연령별 1인가구(20세 이상, 일반가구)",
    )
    cands = [limited]
    if have_full_table:
        cands.append(_cand("B", 2, checks={"year": True}, tbl_nm="성 및 연령별 1인가구"))
    trace = {}
    if use_handoff:
        res = asyncio.run(d.compute_from_handoff(question, q, _found(cands), trace))
    else:
        res = asyncio.run(d.answer(question, q, {"status": "ok", "recommendations": cands}, trace))
    assert res is not None
    if have_full_table:
        assert res["status"] == "ok"
        assert computed["tried"] == ["B"]
    else:
        assert res["status"] == "band_mismatch" and "value" not in res["result"]
        assert "20세 이상만 집계" in res["answer"] and res["sources"][0]["tbl_id"] == "A"
        assert computed["tried"] == []


@pytest.mark.parametrize(
    ("question", "limit"),
    [
        ("1인 가구 중 20세 이상 비율", "20세 이상"),
        ("18세 이상 1인 가구 중 70세 이상 비율", "20세 이상"),
        ("20세 이상 1인 가구 중 70세 이상 비율", None),
        ("70세 이상 1인 가구 중 여성 비율", None),
        ("노인 1인 가구 중 여성 비율", None),
        ("1인 가구 중 노인 비율", "20세 이상"),
        ("성인 1인 가구 중 여성 비율", "20세 이상"),
        ("노인과 청년 1인 가구 중 여성 비율", "20세 이상"),
        ("청년과 노인 1인 가구 중 여성 비율", "20세 이상"),
        ("65세 이상과 청년 1인 가구 중 여성 비율", "20세 이상"),
    ],
)
def test_age_limit_checks_the_population_side_of_a_ratio(question, limit) -> None:
    assert d.age_limit("성별·연령별 1인가구(20세 이상, 일반가구)", question) == limit


def test_named_age_in_a_list_does_not_widen_an_explicit_band() -> None:
    assert qa.resolved_ages("70세 이상 노인과 청년 1인 가구") == [[70, None], [19, 34]]


@pytest.mark.parametrize(("item", "minimum"), [("15살 넘은", 15), ("65세 초과", 66)])
def test_search_and_calculation_agree_on_age_cutoff(item, minimum) -> None:
    assert qa.extract_ages(item) == [[minimum, None]]
    understood = search_slots.empty_slots(item)
    understood["conditions"]["items"] = [item]
    table = {"name_n": "혼인상태별인구", "meta_n": "", "age_cov": (minimum, None)}
    assert search.check(table, understood)[f"item:{item}"]
    table["age_cov"] = (minimum + 1, None)
    assert not search.check(table, understood)[f"item:{item}"]


@pytest.mark.parametrize(
    ("table", "question"),
    [
        ("성별 통근 통학 인구(12세 이상)-시군구", "2020년 서울 통근 인구 몇 명"),
        ("출생자녀수별 기혼여성인구(15세 이상)-시도", "아이 둘 낳은 기혼여성 수"),
        ("1년 전 거주지별 인구(1세 이상)", "서울 1년 전 거주지별 인구 추이"),
    ],
)
def test_count_queries_allow_the_tables_survey_age(table, question) -> None:
    assert d.age_limit(table, question) is None


@pytest.mark.parametrize(
    ("question", "limit"),
    [
        ("2010년 통근·통학 인구 중 승용차 이용 비율은?", None),
        ("통근 인구 중 버스 비율", None),
        ("여성 인구 중 통근 비율", "12세 이상"),
        ("전체 인구 중 통근하는 사람 비율", "12세 이상"),
        ("승용차로 통근하는 사람 비율은?", "12세 이상"),
    ],
)
def test_ratio_within_the_tables_own_population_is_not_a_band_mismatch(question, limit) -> None:
    """변형셋 P-095: 통근 · 통학 인구는 12세 이상으로 정의되므로 그 안의 비율은 계산한다 (11/25)"""
    table = "성, 연령 및 이용 교통 수단별 통근 통학 인구(12세 이상)-시군구"
    assert d.age_limit(table, question) == limit


@pytest.mark.parametrize(
    ("table", "question", "limit"),
    [
        ("시군구별 외국인주민 현황(15세 이상)", "외국인 중 여성 비율", "15세 이상"),
        ("직업별 여성인구(15세이상)-시도", "여성 인구 중 취업 비율", "15세이상"),
    ],
)
def test_population_word_must_be_a_whole_word_of_the_table_name(table, question, limit) -> None:
    """'외국인'은 '외국인주민'의, '여성'은 '여성인구'의 글자 일부일 뿐이다:
    표의 연령 제한이 질문의 모집단을 줄이므로 거절한다 (11/26 리뷰)"""
    assert d.age_limit(table, question) == limit


def test_table_topic_words_do_not_pick_a_cell_by_partial_name() -> None:
    """변형셋 P-017 · 085 · 019: '외국인 주민'이 '외국인근로자' · '주민등록인구'를,
    '한국에서'가 '중국(한국계)'를 골랐다고 보고 되물었다 (11/25)"""
    kinds = d.Dim(
        2,
        "거주외국인별",
        {"A0": "합계", "A1": "외국인근로자", "A2": "국적취득자", "A3": "주민등록인구"},
    )
    topic = "시도별 외국인주민 현황(2006)"
    assert d._word_hits("2006년 경기도 외국인 주민 수", kinds) == ["A1", "A3"]
    assert d._word_hits("2006년 경기도 외국인 주민 수", kinds, topic) == []
    assert d._word_hits("외국인 근로자 몇 명", kinds, topic) == ["A1"]
    assert d._word_hits("국적취득자 몇 명", kinds, topic) == ["A2"]
    nations = d.Dim(2, "국적별", {"B0": "계", "B1": "중국(한국계)", "B2": "러시아(한국계)"})
    student = "한국국적을 가지지 않은 자-유학생(계)(2008~2015)"
    assert d._word_hits("2009년 한국에서 공부하던 외국 유학생", nations, student) == []


def test_table_topic_word_on_items_counts_only_when_it_names_one_item() -> None:
    """변형셋 P-015: '통근'이 '통근·통학 인구' · '통근·통학버스'에 걸려 '전철 지하철'과 합쳤다.
    항목 하나에만 걸리면('다문화가구' → '다문화가구 현황') 그 항목을 말한 것이다"""
    items = d.Dim(
        0, "항목", {"T1": "통근·통학 인구(12세 이상)", "T2": "통근·통학버스", "T3": "전철 지하철"}
    )
    commute = "성, 연령 및 이용 교통 수단별 통근 통학 인구(12세 이상)-시군구"
    assert d._word_hits("2010년 전철로 통근이나 통학한 사람", items) == ["T3", "T1", "T2"]
    assert d._word_hits("2010년 전철로 통근이나 통학한 사람", items, commute) == ["T3"]
    one = d.Dim(0, "항목", {"T001": "다문화가구 현황"})
    assert d._word_hits("2020년 서울 다문화가구 수는?", one, "읍면동별 다문화가구 현황") == ["T001"]
    vital = d.Dim(
        0, "항목", {"T1": "출생건수", "T2": "사망건수", "T3": "혼인건수", "T4": "이혼건수"}
    )
    title = "읍면동/성별/인구동태건수(출생,사망,혼인,이혼)"
    assert d._word_hits("2020년 서울 이혼 몇 건이야", vital, title) == ["T4"]


def test_table_topic_word_still_picks_a_cell_named_by_it() -> None:
    """표 이름에 분류가 나열된 표: 질문이 그중 하나를 말하면 그 칸이다
    (전체 표 검사에서 찾은 경계)"""
    change = d.Dim(2, "특성별", {"0": "전체", "1": "미혼→혼인 변화", "2": "미출산→출산 변화"})
    title = "성별, 소득수준별 혼인·출산 변화 비율(1년 단위)"
    assert d._word_hits("소득별 혼인 변화 비율", change, title) == ["1"]
    nations = d.Dim(2, "국적(지역)별", {"0": "계", "1": "중국", "2": "무국적"})
    assert (
        d._word_hits("국적별 등록외국인", nations, "시군구별 및 국적(지역)별 등록외국인 현황") == []
    )
    ages = d.Dim(2, "연령별", {"0": "계", "1": "20~24세", "2": "연령미상"})
    assert d._word_hits("연령별 사망자", ages, "시도/성/연령(각세)별 사망자수") == []


@pytest.mark.parametrize(
    ("question", "band"),
    [
        ("2010년에 15살 넘은 사람 중에 결혼 안 한 사람 비율 몇 퍼센트였어?", [15, None]),
        ("강북구에 100살 넘은 장애인 몇 명이야?", [100, None]),
        ("65세 넘는 70세 이하 1인 가구", [65, 70]),
        ("65세 초과", [66, None]),
        ("65세 초과 70세 이하 1인 가구", [66, 70]),
    ],
)
def test_colloquial_age_cutoff_includes_the_stated_age(question, band) -> None:
    assert qa.extract_ages(question) == [band]


def test_handoff_retries_others_when_the_exact_table_fails(computed) -> None:
    computed["fail"] = {"A"}
    cands = [
        _cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"}),
        _cand("B", 2, checks={"year": False}),
        _cand("D", 3, checks={"year": True}),
    ]
    trace: dict = {}
    res = asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), trace))
    assert res["status"] == "ok" and trace["handoff"]["used"]["tbl_id"] == "D"
    assert sorted(computed["tried"]) == ["A", "D"]
    steps = {s["tbl_id"]: s for s in trace["dynamic"]}
    assert steps["B"]["skip"] == "통계표 찾기 조건 불충족 (year)"
    assert steps["D"]["retry"]


def test_handoff_falls_back_to_an_edition_with_the_asked_year(computed) -> None:
    edition = {"tbl_id": "A2020", "period": "2020-2024", "start_year": 2020, "end_year": 2024}
    cands = [
        _cand(
            "A",
            1,
            picked=True,
            checks={"year": False, "sex": True},
            years=(2010, 2019),
            editions=[edition],
        )
    ]
    trace: dict = {}
    res = asyncio.run(
        d.compute_from_handoff(Q1, BASE, _found(cands, status="partial_match"), trace)
    )
    assert res["status"] == "ok"
    assert trace["handoff"]["used"] == {"tbl_id": "A2020", "kind": "edition"}
    assert trace["dynamic"][0]["skip"] == "통계표 찾기 조건 불충족 (year)"


def test_handoff_revives_exclude_and_target_checks(computed) -> None:
    cands = [_cand("A", 1, picked=True, checks={"year": True})]
    trace: dict = {}
    u = _understanding(exclude=["귀화자"])
    assert asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands, u), trace)) is None
    assert "빼 달라는" in trace["dynamic"][0]["skip"]
    trace = {}
    u = _understanding(target="유학생")
    assert asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands, u), trace)) is None
    assert "대상 '유학생'" in trace["dynamic"][0]["skip"]
    named = [_cand("A", 1, picked=True, checks={"year": True}, tbl_nm="유학생 1인가구")]
    res = asyncio.run(d.compute_from_handoff(Q1, BASE, _found(named, u), {}))
    assert res["status"] == "ok"


def test_target_word_check_trusts_an_exact_review(computed) -> None:
    u = _understanding(target="해외 유학생")
    exact = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"})]
    assert asyncio.run(d.compute_from_handoff(Q1, BASE, _found(exact, u), {}))["status"] == "ok"
    partial = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "partial"})]
    trace: dict = {}
    assert asyncio.run(d.compute_from_handoff(Q1, BASE, _found(partial, u), trace)) is None
    assert "대상 '해외 유학생'" in trace["dynamic"][0]["skip"]


def test_handoff_computes_with_search_reading(computed, monkeypatch) -> None:
    monkeypatch.setattr(
        indicators,
        "resolve_region",
        lambda name, *a, **k: {"status": "ok", "display": "부산광역시"},
    )
    cond = {**_understanding()["conditions"], "region": "부산", "year": 2022, "sex": "여"}
    age = {"expr": "노인", "lo": 65, "hi": None, "basis": "노인복지법"}
    u = _understanding(conditions=cond, age=age)
    parsed = {**BASE, "type": "other"}
    q, diff = d.to_parsed(u, parsed)
    assert (q["regions"], q["year"], q["sex"], q["ages"]) == (
        ["부산광역시"],
        2022,
        "여",
        [[65, None]],
    )
    assert q["type"] == "value" and q["age_group"]["basis"] == "노인복지법"
    assert diff == {
        "regions": [["서울"], ["부산광역시"]],
        "year": [2020, 2022],
        "sex": ["계", "여"],
    }
    q2, _ = d.to_parsed(_understanding(), {**BASE, "regions": ["서울", "부산"]})
    assert q2["regions"] == ["서울", "부산"] and q2["sex"] == "계"


@pytest.mark.parametrize(
    ("question", "sex"),
    [
        ("서울 경력단절여성이 있는 가구 수", "계"),
        ("서울 남성 가구주의 경력단절여성이 있는 가구 수", "남"),
    ],
)
def test_search_handoff_keeps_corrected_sex_for_household_member_terms(question, sex) -> None:
    parsed, diff = d.to_parsed(
        {"conditions": {"sex": "여"}}, {**BASE, "sex": sex}, question=question
    )
    assert parsed["sex"] == sex and "sex" not in diff


@pytest.mark.parametrize(
    ("spouse", "search_sex", "sex", "after"),
    [
        ("외국인 아내", None, "여", "계"),  # '외국인 여성과 결혼한' 의 여성은 배우자
        ("외국인 남편", None, "남", "계"),
        ("외국인 아내", "계", "여", "계"),
        ("외국인 아내", "여", "여", "여"),  # 표 찾기도 성별을 읽었으면 그대로
        (None, None, "여", "여"),  # 배우자 조건이 없으면 그대로
        ("외국인 아내", None, "계", "계"),
    ],
)
def test_spouse_words_are_not_a_sex_condition(spouse, search_sex, sex, after) -> None:
    u = _understanding(spouse=spouse)
    u["conditions"]["sex"] = search_sex
    parsed = {**BASE, "sex": sex, "split_sex": True}
    changed = d.spouse_not_sex(parsed, u)
    assert parsed["sex"] == after and changed is (after != sex)
    if changed:
        assert "split_sex" not in parsed
        assert parsed["corrections"] == [
            f"sex: '{sex}' → '계' (배우자 조건 '{spouse}'의 성별 낱말)"
        ]


def test_handoff_drops_spouse_sex_for_every_later_step(computed, monkeypatch) -> None:
    """표 계산 입구에서 질문 단위 조건을 고쳐, 표 계산과 그 뒤 단계가 모두 '계'를 본다
    ('2015년 외국인 여성과 결혼한 사람들 중의 이혼률': '여'로 남아 표마다
    '성별 구분 없음'으로 빠졌다)"""
    seen = []
    build = d.build

    def spy(tbl_id, question, parsed, forced=None, slots=None):
        seen.append(parsed.get("sex"))
        return build(tbl_id, question, parsed, forced, slots)

    monkeypatch.setattr(d, "build", spy)
    parsed = {**BASE, "sex": "여"}
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"})]
    res = asyncio.run(
        d.compute_from_handoff(Q1, parsed, _found(cands, _understanding(spouse="외국인 아내")), {})
    )
    assert res["status"] == "ok"
    assert seen and set(seen) == {"계"}
    assert parsed["sex"] == "계"


def test_school_going_is_commute_only_with_movement() -> None:
    assert {"통근", "통학"} <= {
        w for w in ("통근", "통학") if w in d.table_words("출근하거나 학교 가는 사람 수")
    }
    assert "통학" in d.table_words("버스 타고 학교에 다니는 학생 수")
    assert "통학" not in d.table_words("학교 다니는 학생 몇 명이야")
    words = d.table_words("지하철 타고 고등학교 다니는 학생 수")
    assert "고등학교" in words and "통학" not in words


def test_handoff_drops_guessed_year() -> None:
    no_year = _understanding(conditions={**_understanding()["conditions"], "year": None})
    q = {**BASE, "type": "other", "year": 2025}
    assert d.drop_guessed_year("버스로 출근하는 사람 수", no_year, q) and q["year"] is None
    for said in ("2023년 버스로 출근하는 사람 수", "작년 버스로 출근하는 사람 수"):
        q = {**BASE, "type": "other", "year": 2023}
        assert not d.drop_guessed_year(said, no_year, q) and q["year"] == 2023
    q = {**BASE, "year": 2020}
    assert not d.drop_guessed_year("버스로 출근하는 사람 수", _understanding(), q)
    assert q["year"] == 2020


def test_handoff_notice_has_notes_and_age_basis() -> None:
    entry = {"kind": "picked", "notes": ["2020.11.1. 기준입니다."]}
    age = {"expr": "노인", "lo": 65, "hi": None, "basis": "노인복지법"}
    combine = {"out_of_scope": ["집값"]}
    text = d.handoff_notice(entry, {"age": age}, combine, "2020년 판 기준")
    assert text == (
        "2020년 판 기준. 2020.11.1. 기준입니다. "
        "'노인'은(는) 65세 이상으로 계산했습니다 (노인복지법). "
        "집값은(는) 인구 통계가 아니라 답하지 못했습니다"
    )


def test_handoff_missing_or_multi_uses_old_answer(monkeypatch) -> None:
    called = []

    async def old(question, parsed, found, trace):
        called.append(found.get("status"))
        return None

    multi = []

    async def several(question, parsed, found, trace):
        multi.append(len(found["handoff"]["targets"]))
        return None

    monkeypatch.setattr(d, "answer", old)
    monkeypatch.setattr(d, "multi_answer", several)
    asyncio.run(d.compute_from_handoff(Q1, BASE, {"status": "ok"}, {}))
    assert called == ["ok"]
    two = _found([_cand("A", 1, picked=True)])
    two["handoff"]["targets"].append({"candidates": []})
    asyncio.run(d.compute_from_handoff(Q1, BASE, two, {}))
    assert multi == [2]
    refused = _found([], status="clarify")
    refused["handoff"]["targets"] = []
    assert asyncio.run(d.compute_from_handoff(Q1, BASE, refused, {})) is None


def test_handoff_exclude_ignores_region_names(computed, monkeypatch) -> None:
    monkeypatch.setattr(
        indicators, "find_regions", lambda text: ["서울특별시"] if "서울" in text else []
    )
    cands = [_cand("A", 1, picked=True, checks={"year": True})]
    res = asyncio.run(
        d.compute_from_handoff(Q1, BASE, _found(cands, _understanding(exclude=["서울"])), {})
    )
    assert res["status"] == "ok"
    trace: dict = {}
    u = _understanding(exclude=["서울", "귀화자"])
    assert asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands, u), trace)) is None
    assert "귀화자" in trace["dynamic"][0]["skip"] and "서울" not in trace["dynamic"][0]["skip"]


def test_handoff_offers_an_alternative_when_nothing_computes(computed, monkeypatch) -> None:
    from app.core.config import get_settings
    from app.services.review import alternative

    monkeypatch.setattr(get_settings(), "handoff_alternatives", True)
    computed["fail"] = {"A"}
    seen = {}

    async def judge(question, failures, alts):
        seen["alts"] = [a["entry"]["tbl_id"] for a in alts]
        return {
            "action": "offer",
            "offers": [{"id": "A1", "label": "다른 표 기준"}],
            "reason": "r",
        }, "gemma"

    monkeypatch.setattr(alternative, "judge", judge)
    calls = {"D": 0}
    inner = d._build

    async def build_d_later(tbl_id, *args, **kwargs):
        if tbl_id == "D":
            calls["D"] += 1
            if calls["D"] == 1:
                return None, "질문의 말과 맞는 칸이 없음"
        return await inner(tbl_id, *args, **kwargs)

    monkeypatch.setattr(d, "_build", build_d_later)
    cands = [
        _cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"}),
        _cand("D", 2, checks={"year": True}),
    ]
    trace: dict = {}
    res = asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), trace))
    assert seen["alts"] == ["D"]
    assert res["status"] == "clarify_question" and res["clarification"]["kind"] == "alternative"
    assert res["clarification"]["context"]["answers"][0]["status"] == "ok"
    assert any(s.get("alternative") for s in trace["dynamic"])


@pytest.fixture
def cell_llm(computed, fake_table, monkeypatch):
    from app.services.table_binding import cell_pick

    computed["fail"] = {"A"}
    fake_table["tables"]["A"] = (ONE_PERSON, 1, "시군구")
    state = {"reply": None, "groups": None}

    async def judge(question, understanding, tbl_nm, groups):
        state["groups"] = [(g.no, g.name, [n for _, n in g.cells]) for g in groups]
        return state["reply"], "gemma"

    monkeypatch.setattr(cell_pick, "judge", judge)
    remembered = []

    async def remember(parsed, tbl_id, forced, res, words=()):
        remembered.append((tbl_id, forced, list(words)))

    monkeypatch.setattr(d, "_remember", remember)
    state["remembered"] = remembered
    return state


def test_cell_llm_computes_a_table_the_rule_could_not(cell_llm) -> None:
    cell_llm["reply"] = {
        "fits": "예",
        "picks": {"항목": "1"},
        "read_as": [{"질문": "혼자 사는 집", "표": "1인가구"}],
        "reason": "r",
    }
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"})]
    trace: dict = {}
    q = "2020년 서울 혼자 사는 집 수"
    res = asyncio.run(d.compute_from_handoff(q, BASE, _found(cands), trace))
    assert res["status"] == "ok"
    assert cell_llm["groups"] == [(0, "항목", ["1인가구", "남자", "여자"])]
    steps = [s for s in trace["dynamic"] if s.get("tbl_id") == "A"]
    assert steps[0]["skip"] == "질문의 말과 맞는 칸이 없음"
    assert steps[0]["cell_llm"]["result"] == {"0": "T00"}
    assert steps[-1]["by"] == "cell_llm" and steps[-1]["forced"] == {0: "T00"}
    assert (
        "질문의 '혼자 사는 집'을(를) 표의 '1인가구'(으)로 보고 계산했습니다"
        in (res["parsed"]["dynamic_spec"]["note"])
    )
    assert cell_llm["remembered"] == [("A", {0: "T00"}, [["혼자 사는 집", "1인가구"]])]


def _judged(cell_llm, fake_table, monkeypatch, fail: set, reply_for) -> list:
    from app.services.table_binding import cell_pick

    for t in fail:
        fake_table["tables"][t] = (ONE_PERSON, 1, "시군구")
    called: list[str] = []

    async def judge(question, understanding, tbl_nm, groups):
        called.append(tbl_nm[0])
        return reply_for(tbl_nm[0]), "gemma"

    monkeypatch.setattr(cell_pick, "judge", judge)
    return called


YES = {"fits": "예", "reason": "r", "read_as": None, "picks": {"항목": "1"}}
NO = {"fits": "아니오", "reason": "r", "read_as": None, "picks": {}}


def test_cell_llm_is_not_called_below_a_table_the_rule_computed(
    cell_llm, computed, fake_table, monkeypatch
) -> None:
    computed["fail"] = {"A", "D", "F"}
    called = _judged(cell_llm, fake_table, monkeypatch, {"A", "D", "F"}, lambda t: YES)
    cands = [
        _cand("A", 1, picked=True, checks={"year": True}, review={"match": "partial"}),
        _cand("D", 2, checks={"year": True}),
        _cand("E", 3, checks={"year": True}),
        _cand("F", 4, checks={"year": True}),
    ]
    trace: dict = {}
    res = asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), trace))
    assert res["status"] == "ok" and trace["handoff"]["used"]["tbl_id"] == "A"
    assert called == ["A"]


def test_cell_llm_goes_down_in_rank_until_one_computes(
    cell_llm, computed, fake_table, monkeypatch
) -> None:
    computed["fail"] = {"A", "D", "F"}
    called = _judged(cell_llm, fake_table, monkeypatch, {"A", "D", "F"}, lambda t: NO)
    cands = [
        _cand("A", 1, picked=True, checks={"year": True}, review={"match": "partial"}),
        _cand("D", 2, checks={"year": True}),
        _cand("E", 3, checks={"year": True}),
        _cand("F", 4, checks={"year": True}),
    ]
    trace: dict = {}
    res = asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), trace))
    assert trace["handoff"]["used"]["tbl_id"] == "E" and res["status"] == "ok"
    assert called == ["A", "D"]


def test_cell_llm_calls_stop_at_the_cap(cell_llm, computed, fake_table, monkeypatch) -> None:
    fail = {"A", "D", "E", "F", "G"}
    computed["fail"] = fail
    called = _judged(cell_llm, fake_table, monkeypatch, fail, lambda t: NO)
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "partial"})]
    cands += [_cand(t, i, checks={"year": True}) for i, t in enumerate("DEFG", start=2)]
    trace: dict = {}
    assert asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), trace)) is None
    assert called == ["A", "D", "E"]
    skipped = [s["tbl_id"] for s in trace["dynamic"] if s.get("cell_llm_skip")]
    assert skipped == ["F", "G"]


def test_cell_llm_says_the_table_does_not_fit(cell_llm) -> None:
    cell_llm["reply"] = {"fits": "아니오", "picks": {}, "reason": "r"}
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"})]
    trace: dict = {}
    assert asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), trace)) is None
    assert trace["dynamic"][0]["cell_llm"]["result"] == "표에 없음"
    assert not any(s.get("by") == "cell_llm" for s in trace["dynamic"])


def test_cell_llm_unsure_answers_first_candidate_and_keeps_options(cell_llm) -> None:
    """칸 고르기 LLM 이 못 정한 분류: 묻지 않고(11/26) 표도 버리지 않는다(11/27 세진). 첫 후보
    칸으로 답하고 후보를 settled 에 남겨 판정이 거절하면 repick 이 돈다"""
    cell_llm["reply"] = {"fits": "예", "picks": {"항목": "정할 수 없음"}, "reason": "r"}
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"})]
    trace: dict = {}
    res = asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), trace))
    assert res is not None and res["status"] == "ok" and not res.get("clarification")
    st = res["result"]["settled"][-1]
    assert st["dim_name"] == "항목" and st["chosen"] == st["options"][0][0]
    assert len(st["options"]) >= 2
    step = next(s for s in trace["dynamic"] if s.get("cell_llm_first"))
    assert step["cell_llm_first"] == ["항목"]


@pytest.mark.parametrize("read_as", [None, [{"질문": "홀로 사는 가구", "표": "1인가구"}]])
def test_cell_llm_cells_count_for_the_condition_check(cell_llm, read_as) -> None:
    cell_llm["reply"] = {"fits": "예", "reason": "r", "read_as": read_as, "picks": {"항목": "1"}}
    u = _understanding()
    u["conditions"]["items"] = ["홀로 사는 가구"]
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"})]
    res = asyncio.run(
        d.compute_from_handoff("2020년 서울 홀로 사는 가구", BASE, _found(cands, u), {})
    )
    assert res["status"] == "ok"


def test_cell_llm_off(cell_llm, monkeypatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "handoff_cell_llm", False)
    cell_llm["reply"] = {"fits": "예", "picks": {"항목": "1"}, "reason": "r"}
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"})]
    assert asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), {})) is None
    assert cell_llm["groups"] is None


def test_cell_llm_fit_skips_the_target_word_check(cell_llm) -> None:
    cell_llm["reply"] = {"fits": "예", "reason": "r", "picks": {"항목": "1"}}
    u = _understanding(target="해외 유학생")
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "partial"})]
    trace: dict = {}
    res = asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands, u), trace))
    assert res["status"] == "ok"
    assert trace["dynamic"][-1]["by"] == "cell_llm"


def test_ratio_does_not_use_region_named_cell(monkeypatch) -> None:
    monkeypatch.setattr(d.indicators, "find_regions", lambda t: [t] if t in ("서울특별시",) else [])
    items = d.Dim(0, "항목", {"T": "통근통학 인구"})
    place = d.Dim(2, "통근통학지별", {"00": "전국", "11": "서울특별시"})
    plan = d.Plan(pick={0: "T", 2: "11"}, matched={2: "11"})
    src = {"table": "X", "item_id": "T", "filters": {}}
    spec, why = d._ratio({"name": "비율"}, src, plan, [items, place], {"sex": "계"})
    assert spec is None and why == "비율의 분자·분모를 정하지 못함"


def test_top_region_of_with_one_target_is_not_answered(computed) -> None:
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"})]
    q = "2020년 1인 가구가 가장 많은 시도의 통근 인구는?"
    trace: dict = {}
    assert asyncio.run(d.compute_from_handoff(q, BASE, _found(cands), trace)) is None
    assert any("거르는 지표가 없음" in (s.get("skip") or "") for s in trace["dynamic"])


def test_cut_cell_llm_reply_without_picks_skips_instead_of_failing(cell_llm) -> None:
    cell_llm["reply"] = {"fits": "예", "reason": "r", "_salvaged": True}
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"})]
    trace: dict = {}
    assert asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), trace)) is None
    assert trace["dynamic"][0]["cell_llm"]["result"] == "정할 수 없음 (응답 잘림)"


def test_condition_words_still_checked_without_cell_llm(computed) -> None:
    u = _understanding()
    u["conditions"]["items"] = ["홀로 사는 가구"]
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"})]
    trace: dict = {}
    assert asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands, u), trace)) is None
    assert "홀로 사는 가구" in trace["dynamic"][0]["skip"]


def test_no_year_question_skips_old_tables(computed, monkeypatch) -> None:
    monkeypatch.setattr(d, "_recent_floor", lambda: 2020)
    u = _understanding()
    u["conditions"]["year"] = None
    cands = [
        _cand("OLD", 1, picked=True, checks={"region_level": True}, years=(1970, 1980)),
        _cand("NEW", 2, checks={"region_level": True}, years=(1990, 2025)),
    ]
    trace: dict = {}
    parsed = {k: v for k, v in BASE.items() if k != "year"}
    res = asyncio.run(d.compute_from_handoff("서울 1인 가구 수", parsed, _found(cands, u), trace))
    assert res["status"] == "ok" and trace["handoff"]["used"]["tbl_id"] == "NEW"
    assert "1980년까지인 표" in trace["dynamic"][0]["skip"]


def test_only_old_tables_answer_with_their_last_year_disclosed(computed, monkeypatch) -> None:
    # 최근 표가 계산하지 못하고 옛 표만 남았다: 옛 표의 마지막 해로 답하고 첫 문장에 밝힌다
    monkeypatch.setattr(d, "_recent_floor", lambda: 2020)
    u = _understanding()
    u["conditions"]["year"] = None
    cands = [
        _cand("OLD", 1, picked=True, checks={"region_level": True}, years=(1970, 1980)),
        _cand("NEW", 2, checks={"region_level": False}, years=(1990, 2025)),
    ]
    trace: dict = {}
    parsed = {k: v for k, v in BASE.items() if k != "year"}
    res = asyncio.run(
        d.compute_from_handoff("지금 서울 1인 가구 수", parsed, _found(cands, u), trace)
    )
    assert res["status"] == "ok" and trace["handoff"]["used"]["tbl_id"] == "OLD"
    cc = res["result"]["changed_condition"]
    assert (cc["name"], cc["from"], cc["to"]) == ("연도", "지금", "1980년")
    assert res["answer"].startswith("'") and "1980년 값으로 답합니다" in res["answer"]
    assert trace["dynamic"][0][d.OLD_SKIP] is True


def test_word_inside_cell_name() -> None:
    names = {"T": "통근·통학 인구(12세 이상)", "A": "시내·좌석·마을 버스", "B": "전철 지하철",
             "C": "고속 시외 버스", "D": "통근·통학버스"}  # fmt: skip
    items = d.Dim(0, "항목", names)
    hits = d._text_hits("지하철이랑 시내버스 중에 뭘 더 많이 탔어", [items], set())
    assert sorted(hits[0]) == ["A", "B"]
    kids = d.Dim(0, "항목", {"0": "이혼건수-계", "1": "미성년자녀-없음", "2": "1명"})
    assert d._text_hits("이혼 부부 중 미성년 자녀 없는 경우", [kids], set()) == {0: ["1"]}
    assert d._word_hits("버스 몇 명", items) == []


def test_more_is_a_comparison() -> None:
    assert d._multi_op("지하철이랑 시내버스 중에 뭘 더 많이 탔어") == "compare"
    assert d._multi_op("남자애가 더 많이 태어났어 여자애가 더 많이 태어났어?") == "compare"


@pytest.mark.parametrize(
    ("label", "name"),
    [
        ("이주배경인구_계", "이주배경인구"),
        ("다문화가구_가구원_계", "다문화가구 가구원"),
        ("아내의 연령별: 계", "아내의 연령별"),
        ("통학-계", "통학"),
        ("주택이외의 거처_계", "주택이외의 거처"),
        ("남자 계", "남자"),
        ("아시아주계", "아시아주"),
        ("외국인계", "외국인"),
        ("기타계", "기타"),
        ("중국계", "중국계"),
        ("일본계", "일본계"),
        ("중국_한국계", "중국 한국계"),
        ("연금 지급·증액 및 1세대 연금 자녀 승계", "연금 지급·증액 및 1세대 연금 자녀 승계"),
        ("합계", "합계"),
    ],
)
def test_label_name_drops_total_tail_and_underscores(label: str, name: str) -> None:
    assert d._label_name(label) == name


def test_descent_cells_are_not_subtotals() -> None:
    codes = {"0": "계", "1": "아시아주계", "2": "중국", "3": "중국계", "4": "통학-계"}
    nat = d.Dim(2, "국적별", codes)
    assert d._leaf_codes(nat) == ["2", "3"]
    assert d.is_subtotal("아시아주계") and d.is_subtotal("일반가구-계")
    assert not d.is_subtotal("중국계") and not d.is_subtotal("자녀 승계")


@pytest.mark.parametrize(
    ("term", "name"),
    [
        ("이주배경인구_계 수", "이주배경인구 수"),
        ("이주배경인구_계", "이주배경인구"),
        ("다문화가구_가구원_계 수", "다문화가구 가구원 수"),
        ("이주배경인구 수", "이주배경인구 수"),
        ("중국_한국계 인구", "중국 한국계 인구"),
    ],
)
def test_question_term_drops_raw_total_marks(term: str, name: str) -> None:
    item = d.Dim(0, "항목", {"T10": "이주배경인구_계", "T20": "다문화가구_가구원_계"})
    code = "T20" if "가구원" in term else "T10"
    if "중국" in term:
        item = d.Dim(0, "항목", {"T30": "중국_한국계", "T40": "일본계"})
        code = "T30"
    plan = d.Plan(pick={0: code}, matched={0: code})
    assert d._name({"term": term}, [item], plan, True, unit="명") == name
    assert plan.pick == {0: code}


MEMBERS = [
    d.Dim(0, "항목", {"T001": "다문화가구 현황"}),
    d.Dim(1, "행정구역(읍면동)별", {"00": "전국", "11": "서울특별시"}),
    d.Dim(2, "다문화가구별", {"A01": "합계", "A02": "한국인배우자", "A04": "자녀"}),
]
HOUSEHOLDS = [
    d.Dim(0, "항목", {"T1": "다문화가구_계", "T2": "다문화가구원_계"}),
    d.Dim(1, "행정구역별(시군구)", {"00": "전국", "11": "서울특별시"}),
]


@pytest.mark.parametrize(
    ("tbl_id", "unit", "question", "expected_unit"),
    [
        ("MEMBERS", "명", "2020년 서울 다문화가구 수는?", None),
        ("MEMBERS", "명", "2020년 서울 다문화가구 몇 개인가요?", None),
        ("MEMBERS", "명", "2020년 서울 다문화가구 몇 가구인가요?", None),
        ("MEMBERS", "명", "2020년 서울 다문화가구 얼마야?", None),
        ("MEMBERS", "명", "2020년 서울 다문화가구 자녀 수는?", "명"),
        ("MEMBERS", "명", "2020년 서울 다문화가구는 몇 명이야?", "명"),
        ("HOUSEHOLDS", "가구", "2020년 서울 다문화가구 수는?", "가구"),
        ("HOUSEHOLDS", "명", "2020년 서울 다문화가구 수는?", "가구"),
        ("HOUSEHOLDS", "천명", "2020년 서울 다문화가구 몇 개인가요?", "천가구"),
        ("HOUSEHOLDS", "명", "2020년 서울 다문화가구원 수는?", "명"),
        # 표 단위가 '가구'라도 가구원 칸은 사람 수 (11/26: 판정이 "가구 수로 답함"으로 막았다)
        ("HOUSEHOLDS", "가구", "2020년 서울 다문화가구원 수는?", "명"),
        ("HOUSEHOLDS", "천가구", "2020년 서울 다문화가구원 수는?", "천명"),
    ],
)
def test_household_question_skips_person_count_cells(
    fake_table: dict, monkeypatch, tbl_id: str, unit: str, question: str, expected_unit: str | None
) -> None:
    members = tbl_id == "MEMBERS"
    title = "읍면동별 다문화가구 현황" if members else "시도별 다문화가구(일반가구)-시도"
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": title})
    fake_table["tables"][tbl_id] = (MEMBERS if members else HOUSEHOLDS, 1, "시도")
    fake_table["units"][tbl_id] = (unit, True)
    parsed = {**BASE, "indicator": "", "term": ""}
    spec, why = d.build(tbl_id, question, parsed)
    if expected_unit:
        assert spec is not None, why
        assert spec["unit"] == expected_unit
    else:
        assert spec is None and "사람 수" in str(why)


@pytest.mark.parametrize(
    "title",
    [
        "성별/연령별/혼인상태별/세대구성별 인구(일반가구)-시군구",
        "성, 연령 및 세대구성별 인구 - 시군구",
        "성/혼인상태/연령/세대구성별 인구-시도",
        "연령별/세대구성별 경력단절여성인구(20세이상, 일반가구)-시군구",
    ],
)
def test_population_table_household_category_never_changes_people_to_households(
    fake_table, monkeypatch, title
) -> None:
    tbl_id = "POPULATION"
    dims = [d.Dim(0, "항목", {"T1": "비친족가구", "T2": "2세대가구"}), ONE_PERSON[1]]
    fake_table["tables"][tbl_id] = (dims, 1, "시도")
    fake_table["units"][tbl_id] = ("명", True)
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": title})
    parsed = {**BASE, "indicator": "", "term": ""}

    spec, why = d.build(tbl_id, "2020년 인구총조사 기준 서울 비친족가구 수는?", parsed)
    assert spec is None and "집계 대상은 사람 수" in why

    spec, why = d.build(tbl_id, "2020년 서울 비친족가구 인구 수는?", parsed)
    assert spec is not None, why
    assert spec["unit"] == "명" and spec["sources"][0]["item_id"] == "T1"


def test_household_table_uses_general_households_when_dwelling_is_unspecified(
    fake_table, monkeypatch
) -> None:
    tbl_id = "DT_1JC1520"
    items = d.Dim(0, "항목", {"T10": "일반가구", "T20": "주택_계", "T22": "주택_아파트"})
    composition = d.Dim(2, "세대구성별", {"00": "계", "60": "비친족 가구"})
    fake_table["tables"][tbl_id] = ([items, ONE_PERSON[1], composition], 1, "시도")
    fake_table["units"][tbl_id] = ("가구", True)
    monkeypatch.setattr(
        lookup, "_table", lambda _: {"tbl_nm": "세대구성 및 거처의 종류별 가구(일반가구) - 시군구"}
    )
    parsed = {**BASE, "indicator": "", "term": ""}

    for question, code in [
        ("2020년 서울 비친족가구 수는?", "T10"),
        ("2020년 서울 아파트 비친족가구 수는?", "T22"),
    ]:
        spec, why = d.build(tbl_id, question, parsed)
        assert spec is not None, why
        assert spec["unit"] == "가구"
        assert spec["sources"][0]["item_id"] == code
        assert spec["sources"][0]["filters"] == {"c2_id": "60"}


@pytest.mark.parametrize(
    ("term", "name"),
    [
        ("전국 1인 가구 수", "1인 가구 수"),
        ("우리나라 1인 가구 수", "1인 가구 수"),
        ("전국의 1인 가구 수", "1인 가구 수"),
        ("국내이동자 수", "국내이동자 수"),
        ("전국민 1인 가구 수", "전국민 1인 가구 수"),
    ],
)
def test_name_drops_nationwide_words_from_term(term: str, name: str) -> None:
    item = d.Dim(0, "항목", {"T00": "1인가구", "T10": "국내이동자"})
    code = "T10" if "이동" in term else "T00"
    plan = d.Plan(pick={0: code}, matched={0: code})
    assert d._name({"term": term}, [item], plan, True, unit="가구") == name


def test_name_uses_term_when_only_total_cells_were_matched() -> None:
    item = d.Dim(0, "출생지별", {"00": "전국", "11": "서울"})
    plan = d.Plan(pick={0: "00"}, matched={0: "00"})
    assert d._name({"term": "전국 1인 가구 수"}, [item], plan, True, unit="가구") == "1인 가구 수"


BIRTHPLACE = [
    d.Dim(0, "항목", {"00": "전국", "11": "서울", "21": "부산"}),
    d.Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시", "21": "부산광역시"}),
]
BIRTHPLACE_TITLE = "현 거주지별/성별/연령별/출생지별 1인가구(일반가구)-시도"


@pytest.mark.parametrize(
    ("question", "ok"),
    [
        ("2020년 서울 1인 가구 수는?", False),
        ("2020년 전국 1인 가구 수는?", False),
        ("2020년 부산 출생 1인 가구 수는?", True),
        ("2020년 서울에 사는 부산 출신 1인 가구는 몇 가구야?", True),
        ("고향이 부산인 서울 1인 가구 수", True),
    ],
)
def test_region_words_do_not_pick_birthplace_cells(
    fake_table, monkeypatch, question: str, ok: bool
) -> None:
    names = ("서울특별시", "부산광역시", "서울", "부산")
    monkeypatch.setattr(indicators, "_region_names", lambda: names)
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": BIRTHPLACE_TITLE})
    fake_table["tables"]["BIRTH"] = (BIRTHPLACE, 1, "시도")
    fake_table["units"]["BIRTH"] = ("가구", True)
    spec, why = d.build("BIRTH", question, {**BASE, "indicator": "1인 가구", "term": "1인 가구"})
    if ok:
        assert spec is not None, why
        assert spec["sources"][0]["item_id"] == "21"
    else:
        assert spec is None and why == "질문의 말과 맞는 칸이 없음"


@pytest.mark.parametrize(
    ("name", "place"),
    [
        ("부산", True),
        ("부산직할시", True),
        ("부산-구부", True),
        ("전국", True),
        ("전체 출생아수(명)", False),
        ("남편-전체혼인건수", False),
        ("1인가구", False),
    ],
)
def test_place_cell_is_made_of_region_words_only(monkeypatch, name: str, place: bool) -> None:
    known = ["부산", "전체"]
    monkeypatch.setattr(
        indicators, "find_regions", lambda t: [n for n in known if n in t.replace(" ", "")]
    )
    assert d._is_place_cell(name) is place


@pytest.mark.parametrize(
    ("question", "name"),
    [
        ("2020년 서울에 사는 부산 출신 1인 가구는 몇 가구야?", "부산 출신 1인가구 수"),
        ("2020년 서울에 사는 부산에서 태어난 1인 가구 수", "부산에서 태어난 1인가구 수"),
    ],
)
def test_place_cell_name_uses_question_phrase_and_table_target(
    fake_table, monkeypatch, question: str, name: str
) -> None:
    names = ("서울특별시", "부산광역시", "서울", "부산")
    monkeypatch.setattr(indicators, "_region_names", lambda: names)
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": BIRTHPLACE_TITLE})
    fake_table["tables"]["BIRTH"] = (BIRTHPLACE, 1, "시도")
    fake_table["units"]["BIRTH"] = ("가구", True)
    spec, why = d.build("BIRTH", question, {**BASE, "indicator": "", "term": ""})
    assert spec is not None, why
    assert spec["name"] == name and spec["sources"][0]["item_id"] == "21"


def test_birthplace_and_residence_can_share_the_same_name(fake_table, monkeypatch) -> None:
    names = ("서울특별시", "부산광역시", "서울", "부산")
    monkeypatch.setattr(indicators, "_region_names", lambda: names)
    fake_table["tables"]["BIRTH"] = (BIRTHPLACE, 1, "시도")
    fake_table["units"]["BIRTH"] = ("가구", True)
    monkeypatch.setattr(
        lookup,
        "_table",
        lambda tbl_id: {
            "tbl_nm": BIRTHPLACE_TITLE if tbl_id == "BIRTH" else "성 및 연령별 1인가구"
        },
    )
    question = "2020년 서울과 부산에 사는 서울 출신 1인 가구 수를 비교해줘"
    parsed = {**BASE, "type": "compare", "regions": ["서울특별시", "부산"]}
    spec, why = d.build("BIRTH", question, parsed)
    assert spec is not None, why
    assert spec["name"] == "서울 출신 1인가구 수"
    assert spec["sources"][0]["item_id"] == "11"
    resolved = d._with_spec(parsed, spec)
    assert resolved["type"] == "compare" and resolved["regions"] == parsed["regions"]
    assert d.build("DT_1PL1502", question, parsed, {0: "T00"}, {"cells_by_llm": True}) == (
        None,
        "질문의 출생지 조건을 적용할 분류가 이 통계표에 없음",
    )
    assert d.build("BIRTH", question, parsed, {0: "00"}) == (
        None,
        "질문의 출생지 조건이 선택한 칸에 반영되지 않음",
    )


def test_birthplace_condition_is_covered_by_compared_cells(fake_table, monkeypatch) -> None:
    monkeypatch.setattr(indicators, "_region_names", lambda: ("서울", "부산", "대구"))
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": BIRTHPLACE_TITLE})
    item = d.Dim(0, "항목", {**BIRTHPLACE[0].codes, "22": "대구"})
    fake_table["tables"]["BIRTH"] = ([item, BIRTHPLACE[1]], 1, "시도")
    fake_table["units"]["BIRTH"] = ("가구", True)
    question = "2020년 서울에 사는 서울 출신과 부산 출신 1인 가구 수 비교"
    parsed = {**BASE, "type": "compare", "regions": ["서울", "부산"]}
    spec, why = d.build("BIRTH", question, parsed)
    assert spec is not None, why
    assert spec["parts_op"]["codes"] == ["11", "21"]
    assert d._with_spec(parsed, spec)["regions"] == ["서울"]


@pytest.mark.parametrize(
    ("question", "places"),
    [
        ("2020년 서울에 사는 대구 출신 1인 가구 수", ["대구"]),
        ("경기도에서 서울로 통근하는 사람", ["서울"]),
        ("서울에서 부산으로 이사한 사람", ["서울", "부산"]),
        ("5년 전 서울에 살던 인구", ["서울"]),
        ("고향이 대구인 서울 사람", ["대구"]),
        ("서울에서 1인 가구 수", []),
        ("서울 이동 인구", []),
        ("서울에서 부산 출생 1인 가구", ["부산"]),
        ("서울 출생아 수와 부산 출생률", []),
        ("서울 특별시에서 태어난 부산 거주 인구", ["서울특별시"]),
    ],
)
def test_other_places_are_read_per_region_mention(monkeypatch, question, places) -> None:
    known = ["서울특별시", "서울", "부산", "대구", "경기도"]
    monkeypatch.setattr(indicators, "_region_names", lambda: known)
    assert d._other_places(question) == places


def test_destination_region_is_not_a_residence_condition(fake_table, monkeypatch) -> None:
    known = ["서울특별시", "경기도", "서울"]
    monkeypatch.setattr(indicators, "_region_names", lambda: known)
    dims = [
        d.Dim(0, "항목", {"T1": "통근통학인구"}),
        d.Dim(1, "현 거주지별", {"00": "전국", "11": "서울특별시", "41": "경기도"}),
        d.Dim(2, "통근통학지별", {"00": "계", "11": "서울특별시", "41": "경기도"}),
    ]
    fake_table["tables"]["COMMUTE"] = (dims, 1, "시도")
    fake_table["units"]["COMMUTE"] = ("명", True)
    monkeypatch.setattr(
        lookup, "_table", lambda _: {"tbl_nm": "현 거주지별/통근통학지별 통근통학 인구"}
    )
    parsed = {**BASE, "type": "compare", "regions": ["경기도", "서울"], "indicator": "", "term": ""}
    question = "2020년 경기도에서 서울로 통근하는 사람은 몇 명이야?"
    spec, why = d.build("COMMUTE", question, parsed)
    assert spec is not None, why
    assert spec["sources"][0]["filters"] == {"c2_id": "11"}
    q = d._with_spec(parsed, spec)
    assert q["regions"] == ["경기도"] and q["type"] == "value"


@pytest.mark.parametrize("item", ["서울", "서울에 사는", "서울 거주"])
def test_residence_condition_is_covered_by_region_dim(monkeypatch, item: str) -> None:
    names = ("서울특별시", "부산광역시", "서울", "부산")
    monkeypatch.setattr(indicators, "find_regions", lambda t: [n for n in names if n in t])
    plan = d.Plan(pick={0: "21"}, matched={0: "21"})
    slots = {"conditions": {"items": [item, "부산"]}}
    parsed = {**BASE, "regions": ["서울"]}
    assert d.uncovered(slots, plan, BIRTHPLACE, parsed, region_dim=1) is None
    other = {**BASE, "regions": ["부산"]}
    assert d.uncovered({"conditions": {"items": ["서울"]}}, plan, BIRTHPLACE, other, 1)


def test_region_words_pick_cells_when_table_has_no_region_dim(fake_table, monkeypatch) -> None:
    monkeypatch.setattr(indicators, "find_regions", lambda t: ["서울"] if "서울" in t else [])
    fake_table["tables"]["NOREGION"] = ([BIRTHPLACE[0]], None, "전국")
    fake_table["units"]["NOREGION"] = ("가구", True)
    spec, why = d.build("NOREGION", "2020년 서울 1인 가구 수는?", {**BASE, "regions": []})
    assert spec is not None, why
    assert spec["sources"][0]["item_id"] == "11"


GENERATIONS = [
    d.Dim(0, "항목", {"T10": "일반가구-계", "T20": "활동제약자 없는 가구-계"}),
    d.Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"}),
    d.Dim(2, "세대구성별", {"000": "일반가구", "100": "1세대가구-계", "200": "2세대가구-계"}),
]


@pytest.mark.parametrize(
    ("question", "classes", "ok"),
    [
        ("2020년 서울 2세대가구 수는?", ["세대"], True),
        ("2020년 서울 2세대가구 수는?", [], True),
        ("2020년 서울 세대구성별 가구 수는?", ["세대구성"], False),
    ],
)
def test_named_cell_is_not_a_split_view(fake_table, monkeypatch, question, classes, ok) -> None:
    title = "세대구성/가구원 수/활동제약자수별 가구(일반가구)-시도"
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": title})
    fake_table["tables"]["GEN"] = (GENERATIONS, 1, "시도")
    fake_table["units"]["GEN"] = ("가구", True)
    slots = {"conditions": {"classes": classes}}
    spec, why = d.build("GEN", question, {**BASE, "indicator": "", "term": ""}, slots=slots)
    if ok:
        assert spec is not None, why
        assert spec["sources"][0]["item_id"] == "T10"
        assert spec["sources"][0]["filters"] == {"c2_id": "200"}
    else:
        assert spec is None


def test_llm_or_cached_cell_does_not_make_a_split_view_one_value(fake_table, monkeypatch) -> None:
    title = "세대구성/가구원 수/활동제약자수별 가구(일반가구)-시도"
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": title})
    fake_table["tables"]["GEN"] = (GENERATIONS, 1, "시도")
    fake_table["units"]["GEN"] = ("가구", True)
    slots = {"conditions": {"classes": ["세대구성"]}}
    parsed = {**BASE, "indicator": "", "term": ""}
    question = "2020년 서울 가구 수를 세대구성별로 알려줘"
    spec, why = d.build("GEN", question, parsed, forced={2: "200"}, slots=slots)
    assert spec is None and "나눠 보기" in str(why)


DWELLING = [
    d.Dim(0, "항목", {"T1": "일반가구"}),
    d.Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"}),
    d.Dim(2, "거처의 종류별", {"0": "계", "1": "아파트", "2": "단독주택"}),
]


@pytest.mark.parametrize(
    ("question", "kind", "ok"),
    [
        ("2020년 서울 아파트 가구 수를 세대구성별로 알려줘", "composition", False),
        ("2020년 서울 일반가구의 거처의 종류별 구성비", "composition", True),
        ("2020년 서울 가구 중 아파트 비율은?", "value", True),
    ],
)
def test_composition_by_named_class_is_not_replaced_by_another_ratio(
    fake_table, monkeypatch, question: str, kind: str, ok: bool
) -> None:
    title = "거처의 종류별 가구(일반가구)"
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": title})
    fake_table["tables"]["DWELL"] = (DWELLING, 1, "시도")
    fake_table["units"]["DWELL"] = ("가구", True)
    parsed = {**BASE, "type": kind, "indicator": "", "term": ""}
    spec, why = d.build("DWELL", question, parsed)
    if ok:
        assert spec is not None, why
    else:
        assert spec is None and "세대구성별 구성비" in str(why)


@pytest.mark.parametrize(
    ("question", "forced", "item"),
    [
        ("2020년 서울 1인 가구 수는?", {0: "11"}, None),
        ("2020년 서울 1인 가구 수는?", {0: "00"}, "00"),
        ("2020년 서울 출생 1인 가구 수는?", {0: "11"}, "11"),
    ],
)
def test_forced_place_cells_need_the_question_to_ask_them(
    fake_table, monkeypatch, question: str, forced: dict, item: str | None
) -> None:
    names = ("서울특별시", "부산광역시", "서울", "부산")
    monkeypatch.setattr(indicators, "_region_names", lambda: names)
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": BIRTHPLACE_TITLE})
    fake_table["tables"]["BIRTH"] = (BIRTHPLACE, 1, "시도")
    fake_table["units"]["BIRTH"] = ("가구", True)
    parsed = {**BASE, "indicator": "1인 가구", "term": "1인 가구"}
    reused = d.reusable_forced(question, forced, [], BIRTHPLACE, 1)
    assert reused == ({0: item} if item else {})
    spec, why = d.build("BIRTH", question, parsed, forced=forced)
    if item:
        assert spec is not None, why
        assert spec["sources"][0]["item_id"] == item
    else:
        assert spec is None and why == "질문의 말과 맞는 칸이 없음"


DISABLED = [
    d.Dim(0, "항목", {"T1": "장애인 인구_계", "T2": "장애인 인구_남자", "T3": "장애인 인구_여자"}),
    d.Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"}),
    d.Dim(2, "연령별", AGES),
]


def test_group_named_sex_cells_are_a_sex_dimension() -> None:
    assert DISABLED[0].sex_codes() == {"남": "T2", "여": "T3"}
    loose = d.Dim(0, "항목", {"A": "통근_남자", "B": "통학_여자"})
    assert loose.sex_codes() == {}


SEXED_ITEMS = [
    d.Dim(0, "항목", {"T20": "총인구수", "T21": "남자인구수", "T22": "여자인구수"}),
    d.Dim(1, "행정구역(시군구)별", {"00": "전국", "11": "서울특별시"}),
]


def test_sex_written_before_the_item_name_is_a_sex_dimension(fake_table) -> None:
    """'행정구역(시군구)별, 성별 인구수'는 성별이 항목 이름 앞에 붙어 있다 ('남자인구수')"""
    assert SEXED_ITEMS[0].sex_codes() == {"남": "T21", "여": "T22"}
    assert d.Dim(0, "항목", {"A": "남자인구수", "B": "여자가구수"}).sex_codes() == {}
    fake_table["tables"]["SEXED"] = (SEXED_ITEMS, 1, "시도")
    fake_table["units"]["SEXED"] = ("명", True)
    parsed = {**BASE, "indicator": "", "term": "남자 인구", "sex": "남"}
    spec, why = d.build("SEXED", "2025년 서울 남자 인구", parsed)
    assert spec is not None, why
    assert spec["sources"][0]["by_sex"]["남"] == {"item_id": "T21"}


@pytest.mark.parametrize(
    ("question", "sex", "item"),
    [
        ("서울 장애인 중에 18살에서 23살 사이 몇 명이야?", "계", "T1"),
        ("서울 남자 장애인 몇 명이야?", "남", "T1"),
    ],
)
def test_group_word_hitting_both_sex_cells_picks_group_total(
    fake_table, question: str, sex: str, item: str
) -> None:
    fake_table["tables"]["DIS"] = (DISABLED, 1, "시도")
    fake_table["units"]["DIS"] = ("명", True)
    parsed = {**BASE, "indicator": "", "term": "", "sex": sex}
    if "18살" in question:
        parsed["ages"] = [[18, 23]]
    spec, why = d.build("DIS", question, parsed)
    assert spec is not None, why
    assert spec["sources"][0]["item_id"] == item
    if sex == "남":
        assert spec["sources"][0]["by_sex"]["남"] == {"item_id": "T2"}


@pytest.mark.parametrize(
    ("term", "target", "name"),
    [
        ("엄마가 32살에서 37살일 때", "출생", "출생 수"),
        ("1인 가구 수", "1인가구", "1인 가구 수"),
        ("", "출생", "출생 수"),
    ],
)
def test_name_from_table_target_when_only_totals_picked(term: str, target: str, name: str) -> None:
    item = d.Dim(0, "항목", {"0": "계", "1": "남자", "2": "여자"})
    plan = d.Plan(pick={0: "0"}, matched={0: "0"})
    parsed = {"term": term, "indicator": ""}
    assert d._name(parsed, [item], plan, True, strip_age=True, unit="명", target=target) == name


RELIGION = [
    d.Dim(0, "항목", {"0": "내국인", "1": "불교", "2": "기독교(천주교)", "3": "기독교(개신교)"}),
    d.Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"}),
]


@pytest.mark.parametrize(
    ("question", "item"),
    [
        ("2005년에 천주교 믿는 사람 몇 명이었어?", "2"),
        ("2005년 종교별 인구 알려줘", None),
    ],
)
def test_class_held_in_item_dimension_counts_as_named_cell(
    fake_table, monkeypatch, question: str, item: str | None
) -> None:
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": "성/연령/종교별 인구-시군구"})
    fake_table["tables"]["REL"] = (RELIGION, 1, "시도")
    fake_table["units"]["REL"] = ("명", True)
    slots = {"conditions": {"classes": ["종교"]}}
    spec, why = d.build("REL", question, {**BASE, "indicator": "", "term": ""}, slots=slots)
    if item:
        assert spec is not None, why
        assert spec["sources"][0]["item_id"] == item
    else:
        assert spec is None


def test_name_from_underscored_total_cell() -> None:
    item = d.Dim(0, "항목", {"T10": "이주배경인구_계", "T20": "내국인(귀화)_계"})
    plan = d.Plan(pick={0: "T10"}, matched={0: "T10"})
    assert d._name({}, [item], plan, True, unit="명") == "이주배경인구 수"
    unmatched = d.Plan(pick={0: "T10"}, matched={})
    assert d._name({}, [item], unmatched, True, unit="명") == "이주배경인구 수"


def test_name_drops_single_cell_item_and_unit_tail() -> None:
    item = d.Dim(0, "항목", {"T1": "출생사망혼인이혼"})
    kinds = d.Dim(2, "종류별", {"30": "이혼건수(건)", "31": "조이혼율(천명당)"})
    plan = d.Plan(pick={0: "T1", 2: "30"}, matched={0: "T1", 2: "30"})
    assert d._name({}, [item, kinds], plan, True, unit="건") == "이혼건수"
    assert d._name({"term": "이혼 건수"}, [item, kinds], plan, True, unit="건") == "이혼 건수"
    women = d.Dim(0, "항목", {"A": "기혼여성인구(15세 이상)", "B": "미혼"})
    plan = d.Plan(pick={0: "A"}, matched={0: "A"})
    assert d._name({}, [women], plan, True, unit="명") == "기혼여성인구(15세 이상) 수"
    only = d.Dim(0, "항목", {"T3": "혼인"})
    assert d._name({}, [only], d.Plan(pick={0: "T3"}, matched={0: "T3"}), True, unit="건") == (
        "혼인 수"
    )


REAL_UNIT = d._unit


def test_unit_follows_picked_cells_outside_item(monkeypatch) -> None:
    kinds = d.Dim(2, "종류별", {"30": "이혼건수(건)", "31": "조이혼율(천명당)"})
    item = d.Dim(0, "항목", {"T1": "출생사망혼인이혼"})
    dims = [item, d.Dim(1, "행정구역별", {"11": "서울"}), kinds]
    plan = d.Plan(pick={0: "T1", 1: "11", 2: "30"})
    assert d._unit_cells(plan, dims, 1) == {2: ["30"]}
    plan.multi = (2, ["30", "31"], "compare")
    assert d._unit_cells(plan, dims, 1) == {2: ["30", "31"]}

    monkeypatch.setattr(lookup, "_codes", lambda t, n: {c: (f"{n}:{c}",) for c in dims[n].codes})
    monkeypatch.setattr(lookup, "_tbl_key", lambda t: 1)
    unit_of = {"2:30": "건", "2:31": "천명당"}
    seen = []

    def rows(sql, params):
        seen.append(params)
        picked = [unit_of[p] for p in params if p in unit_of]
        return [{"u": picked[0] if picked else "천명당", "whole": bool(picked)}]

    monkeypatch.setattr(d, "_rows", rows)
    monkeypatch.setattr(d, "_unit", REAL_UNIT)
    assert d._unit("T", "T1", {2: ["30"]}) == ("건", True)
    assert d._unit("T", "T1") == ("천명당", False)


def test_sexes_compared_within_item() -> None:
    items = d.Dim(0, "항목", {"0": "계", "1": "남자", "2": "여자"})
    plan, why = d.choose("작년에 남자애가 더 많이 태어났어 여자애가 더 많이 태어났어?",
                         {"sex": "계"}, [items], None)  # fmt: skip
    assert why is None and plan.multi == (0, ["1", "2"], "compare")


def test_husband_wife_dimension_defaults_to_husband() -> None:
    items = d.Dim(0, "항목", {"0": "이혼건수-계", "1": "미성년자녀-없음"})
    couple = d.Dim(1, "성별", {"1": "남편", "2": "아내"})
    plan, why = d.choose("이혼 부부 중 미성년 자녀 없는 경우", {"sex": "계"}, [items, couple], None)
    assert why is None and plan.pick[1] == "1"
    assert "부부 단위 건수" in plan.defaults[0]
    assert d._item_whole(items, "연령/미성년자녀수별 이혼") == "0"


def test_couple_counted_sex_dimension_uses_male_cell() -> None:
    items = d.Dim(0, "항목", {"T3": "혼인"})
    region = d.Dim(1, "시도별", {"00": "전국", "21": "부산광역시"})
    sex = d.Dim(2, "성별", {"1": "남자", "2": "여자"})
    q = "1978년 대구 혼인 건수"
    plan, why = d.choose(q, {"sex": "계"}, [items, region, sex], 1, couple=True)
    assert why is None and plan.pick[2] == "1" and plan.couple
    assert d.COUPLE_NOTE in plan.defaults[-1]
    plan, why = d.choose(q, {"sex": "계"}, [items, region, sex], 1)
    assert why is None and plan.split_sex == {"남": "남자", "여": "여자"} and not plan.couple
    age = d.Dim(3, "연령(각세)별", {"000": "계", "230": "30세", "231": "31세", "232": "32세"})
    plan, why = d.choose(
        q, {"sex": "계", "ages": [[30, 34]]}, [items, region, sex, age], 1, couple=True
    )
    assert why is None and plan.split_sex == {"남": "남편", "여": "아내"} and plan.couple
    assert "남편 · 아내 따로" in plan.defaults[-1]
    plan, why = d.choose(q, {"sex": "여"}, [items, region, sex], 1, couple=True)
    assert why is None and plan.pick[2] == "2" and plan.couple
    plan, why = d.choose(q, {"sex": "남"}, [items, region, sex], 1, couple=True)
    assert why is None and plan.pick[2] == "1" and plan.couple
    plan, why = d.choose(q, {"sex": "남"}, [items, region, sex], 1)
    assert why is None and not plan.couple


def test_couple_table_sex_cell_named_as_people() -> None:
    """부부 단위 표에서 한쪽 성별을 고른 건수는 그 성별의 사람 수 ('혼인한 남자 수')"""
    items = d.Dim(0, "항목", {"T3": "혼인"})
    region = d.Dim(1, "시도별", {"00": "전국", "21": "부산광역시"})
    sex = d.Dim(2, "성별", {"1": "남자", "2": "여자"})
    title = "시도/성별 혼인"
    plan, _ = d.choose("부산 혼인한 남자", {"sex": "남"}, [items, region, sex], 1, couple=True)
    dims = [items, region, sex]
    assert d._name({}, dims, plan, True, unit="건", tbl_nm=title) == "혼인한 남자 수"
    # 질문 이해가 지표 이름을 냈어도(사전 이름 후보를 보다 분류 목록을 덮어써 오류 나던 것)
    said = {"indicator": "혼인 건수"}
    assert d._name(said, dims, plan, True, unit="건", tbl_nm=title) == "혼인한 남자 수"
    # 성별을 묻지 않아 기본으로 남편 칸을 쓴 건수는 그대로 건수
    plan, _ = d.choose("부산 혼인 건수", {"sex": "계"}, [items, region, sex], 1, couple=True)
    assert d._name({}, dims, plan, True, unit="건", tbl_nm=title) != "혼인한 남자 수"


def test_no_sex_total_split_builds_sexes_without_total(monkeypatch) -> None:
    items = d.Dim(0, "항목", {"1": "남자", "2": "여자"})
    region = d.Dim(1, "시도별", {"00": "전국", "11": "서울특별시"})
    kind = d.Dim(2, "초혼연령별", {"0": "15세이상자", "1": "기혼자"})
    monkeypatch.setattr(d, "schema", lambda t: ([items, region, kind], 1, "시도"))
    monkeypatch.setattr(d, "couple_counted", lambda t: False)
    monkeypatch.setattr(d.lookup, "_table", lambda t: {"tbl_nm": "시도/초혼연령/성별 기혼자"})
    monkeypatch.setattr(d, "_unit", lambda *a: ("명", None))
    parsed = {"type": "value", "indicator": "기혼자 수", "regions": ["서울"], "sex": "계"}
    spec, why = d.build("T_NO_TOTAL", "서울 기혼자 수", parsed)
    assert why is None
    by_sex = spec["sources"][0]["by_sex"]
    assert set(by_sex) == {"남", "여"} and by_sex["여"]["label"] == "여자"
    assert d.lookup.needs_split(spec, "계")
    spec, why = d.build("T_NO_TOTAL", "서울 기혼자 비율", {**parsed, "indicator": "기혼자 비율"})
    assert spec is None and "칸을 고르지 못함" in str(why)


def test_couple_note_without_region_dimension() -> None:
    items = d.Dim(0, "항목", {"T00": "이혼건수"})
    sex = d.Dim(1, "성별", {"1": "남자", "2": "여자"})
    kind = d.Dim(2, "유형별", {"0": "계", "1": "출생기준 한국인", "2": "외국인"})
    plan, why = d.choose("다문화 이혼 건수", {"sex": "계"}, [items, sex, kind], None, couple=True)
    assert why is None and plan.pick[1] == "1" and plan.couple
    note = ", ".join(plan.defaults)
    assert d.COUPLE_NOTE_NATIONAL in note and "지역별" not in note


def test_couple_answer_drops_add_sexes_notice() -> None:
    no_total = d.search_answer.NO_TOTAL_NOTE.rstrip(".")
    assert d.table_notice(no_total, True) is None
    assert d.table_notice(f"표 주석 A. {no_total}. 표 주석 B", True) == "표 주석 A. 표 주석 B"
    assert d.table_notice(no_total, False) == no_total
    assert d.table_notice(None, True) is None


def test_couple_counted_compares_national_sums(monkeypatch) -> None:
    dims = [
        d.Dim(0, "항목", {"T3": "혼인"}),
        d.Dim(1, "시도별", {"00": "전국", "21": "부산광역시"}),
        d.Dim(2, "성별", {"1": "남자", "2": "여자"}),
    ]
    monkeypatch.setattr(d, "schema", lambda t: (dims, 1, "시도"))
    monkeypatch.setattr(lookup, "_codes", lambda t, n: {c: (f"{n}:{c}",) for c in dims[n].codes})
    monkeypatch.setattr(lookup, "_tbl_key", lambda t: 1)
    sums = {"m": 283226.0, "f": 283226.0}
    seen = []

    def rows(sql, params):
        seen.append(params)
        return [dict(sums)]

    monkeypatch.setattr(d, "_rows", rows)
    d.couple_counted.cache_clear()
    assert d.couple_counted("T_COUPLE") is True
    assert "1:00" in seen[0]
    sums["f"] = 280000.0
    d.couple_counted.cache_clear()
    assert d.couple_counted("T_COUPLE") is False
    dims[2] = d.Dim(2, "성별", {"0": "계", "1": "남자", "2": "여자"})
    seen.clear()
    d.couple_counted.cache_clear()
    assert d.couple_counted("T_COUPLE") is False and not seen
    d.couple_counted.cache_clear()


def test_item_check_is_left_to_cell_check() -> None:
    entry = {"kind": "picked", "checks": {"item:미성년 자녀 없는 경우": False, "year": True}}
    assert d.skip_reason(entry, False) is None
    assert d.skip_reason({**entry, "checks": {"year": False}}, False)


def test_husband_wife_are_sex_cells() -> None:
    items = d.Dim(0, "항목", {"1": "남편", "2": "아내"})
    plan, why = d.choose("이혼하는 남자 평균 나이", {"sex": "남"}, [items], None)
    assert why is None and plan.pick[0] == "1"


def test_pairs_question_needs_pair_unit(monkeypatch) -> None:
    assert d.PAIRS_ASKED.search("지난해 태어난 쌍둥이 몇 쌍이야?")
    assert not d.PAIRS_ASKED.search("쌍둥이 몇 명")
    assert not d.PAIRS_ASKED.search("1980년 서울에서 이혼한 부부 몇 쌍이야?")


def test_rank_dim_ignores_parentheses() -> None:
    nat = d.Dim(3, "국적(지역)별", {"0": "계", "1": "베트남", "2": "중국"})
    items = d.Dim(0, "항목", {"T": "등록외국인"})
    assert d._rank_dim("등록외국인 국적별로 많은 순서 세 나라", [items, nat], None, "") is nat


def test_rank_dim_reads_the_axis_between_and_its_synonym_on_the_table_side() -> None:
    """'많은 국적 순서로': 순서 앞에 무엇의 순서인지 말할 수 있다. 표 분류가 '국가별'이어도 질문의
    '국적'과 같은 축이다 (동의어 표를 양쪽으로 읽는다)"""
    country = d.Dim(1, "국가별", {"A001": "계", "A002": "태국", "A003": "중국"})
    items = d.Dim(0, "항목", {"T001": "인원", "T002": "구성비"})
    question = "불법체류자 많은 국적 순서로 세 나라"
    assert d._rank_dim(question, [items, country], None, "") is country
    assert d._rank_dim("q", [items, country], None, "", axis="국적") is country
    assert d._rank_dim("인구가 많은 순이동", [items, country], None, "") is None


def test_rank_leaves_out_nested_totals_and_non_categories(monkeypatch) -> None:
    """합계 이름이 없는 분류('내국인' = 종교있음 + 종교없음 + 미상, '종교있음' = 불교 + … + 기타)는
    값으로 묶음 합계를 가려 순위에서 뺀다. '종교없음' · '미상'은 종교의 갈래가 아니다"""
    values = {"T10": 1000, "T20": 600, "T21": 310, "T22": 200, "T23": 50, "T30": 40,
              "T40": 380, "T99": 20}  # fmt: skip
    labels = {"T10": "내국인", "T20": "종교있음", "T21": "불교", "T22": "기독교(개신교)",
              "T23": "기독교(천주교)", "T30": "기타", "T40": "종교없음", "T99": "미상"}  # fmt: skip
    rows = [{"label": labels[c], "value": v} for c, v in values.items()]
    assert d._nested_totals(rows) == [(0, [1, 6, 7]), (1, [2, 3, 4, 5])]

    def value(spec, region, year, sex="계", ages=None):
        code = spec["sources"][0]["item_id"]
        return {"status": "ok", "value": values[code], "unit": "명", "region": "전국"}

    # 표 전체(지역 · 연도마다)에서도 합이 맞는지 다시 본다: 시군구 한 곳의 값
    elsewhere = {"T10": 100, "T20": 61, "T21": 30, "T22": 20, "T23": 6, "T30": 5, "T40": 37,
                 "T99": 2}  # fmt: skip

    def part_rows(tbl_id, col, num, den, fixed, item):
        return [
            (sum(values[c] for c in num), values[den]),
            (sum(elsewhere[c] for c in num), elsewhere[den]),
        ]

    monkeypatch.setattr(lookup, "value", value)
    monkeypatch.setattr(d, "_part_rows", part_rows)
    spec = {
        "name": "인구",
        "sources": [{"table": "T", "item_id": "T10"}],
        "parts_op": {"op": "rank", "col": "item_id", "dim": "종교", "codes": list(values),
                     "labels": [labels[c] for c in values]},
    }  # fmt: skip
    p = {"type": "rank", "regions": [], "year": 2005, "sex": "계"}
    res = d.parts_answer(p, spec, "2005년 신자 수 많은 종교 순위 3위까지")
    assert res["result"]["parts_op"]["labels"] == ["불교", "기독교(개신교)", "기독교(천주교)"]
    assert "내국인, 종교있음: 다른 칸들의 합계라" in res["answer"]
    assert "종교없음, 미상: 종교의 갈래가 아니라" in res["answer"]
    # 한 곳에서 우연히 합이 맞은 칸('태국 5 = 중국 3 + 베트남 2')은 표 전체에서 맞지 않아 둔다
    values = {"A1": 5, "A2": 3, "A3": 2, "A4": 4}
    elsewhere = {"A1": 9, "A2": 4, "A3": 4, "A4": 1}
    names = ["태국", "중국", "베트남", "몽골"]
    spec["parts_op"].update(dim="국적", codes=list(values), labels=names)
    res = d.parts_answer(p, spec, "많은 국적 순서로 세 나라")
    assert res["result"]["parts_op"]["labels"] == ["태국", "몽골", "중국"]


def test_per_average_divides_members_by_households() -> None:
    assert d.PER_AVERAGE.search("가구당 평균 가구원 수 알려줘")
    items = d.Dim(0, "항목", {"a": "총가구_가구", "b": "총가구_가구원_계", "c": "일반가구_가구",
                              "e": "일반가구_가구원_계"})  # fmt: skip
    spec = d._per_average("T", [items, d.Dim(1, "행정구역별", {"00": "전국"})], 1, "시도")
    src = spec["sources"][0]
    assert (src["item_id"], src["den_item_id"], src["den_scale"]) == ("e", "c", 1)
    assert spec["name"] == "가구당 평균 가구원 수" and spec["unit"] == "명"
    assert d._per_average("T", [d.Dim(0, "항목", {"a": "가구"})], None, "시도") is None


def test_per_average_uses_the_published_average_cell() -> None:
    region = d.Dim(1, "행정구역별", {"00": "전국"})
    kind = d.Dim(2, "거처의종류별", {"00": "계", "10": "주택"})
    items = d.Dim(0, "항목", {"T10": "일반가구", "T20": "가구원", "T30": "가구당 평균인원수"})
    spec = d._per_average("T", [items, region, kind], 1, "전국")
    src = spec["sources"][0]
    assert src["item_id"] == "T30" and "den_item_id" not in src
    assert src["filters"] == {"c2_id": "00"} and spec["kind"] == "value"
    assert spec["formula"] == "KOSIS 공표 값 (항목 가구당 평균인원수)"
    # 평균 칸이 없으면 '가구원' ÷ '일반가구'
    items = d.Dim(0, "항목", {"T10": "일반가구", "T20": "가구원"})
    src = d._per_average("T", [items, region, kind], 1, "전국")["sources"][0]
    assert (src["item_id"], src["den_item_id"]) == ("T20", "T10")


SPOUSE_DIMS = [
    d.Dim(0, "항목", {"T01": "혼인"}),
    d.Dim(1, "시군구별", {"00": "전국", "11": "서울특별시"}),
    d.Dim(2, "외국인 아내의 국적별", {"0000": "계", "1151": "베트남"}),
]


def test_axis_named_by_the_term_is_counted_by_its_total(fake_table, monkeypatch) -> None:
    # '외국인 신부'는 칸 이름이 아니라 분류 이름('외국인 아내의 국적별')에 있다: 그 분류의 계로
    fake_table["tables"]["WIFE"] = (SPOUSE_DIMS, 1, "시군구")
    fake_table["units"]["WIFE"] = ("건", True)
    monkeypatch.setattr(
        lookup, "_table", lambda _: {"tbl_nm": "시도/시군구/외국인 아내의 국적별 혼인"}
    )
    p = {**BASE, "regions": [], "year": 2025, "indicator": "외국인 신부", "term": "외국인 신부"}
    spec, why = d.build("WIFE", "국제결혼 중에 외국인 신부가 많아", p)
    assert spec is not None, why
    assert spec["sources"][0]["filters"]["c2_id"] == "0000"
    assert spec["name"] == "외국인 신부 혼인 건수"
    p = {**p, "indicator": "외국인 신랑", "term": "외국인 신랑"}
    spec, why = d.build("WIFE", "외국인 신랑이 많아?", p)
    assert spec is None and why == "질문의 말과 맞는 칸이 없음"
    assert d.term_in_title("외국인 신랑", "시도/시군구/외국인 남편의 국적별 혼인")
    assert not d.term_in_title("외국인 신랑", "시도/시군구/외국인 아내의 국적별 혼인")


def test_now_asked_words() -> None:
    assert d.NOW_ASKED.search("2015년 대비 지금 얼마나 늘었어")
    assert not d.NOW_ASKED.search("2015년 대비 2020년")


NATION = [
    d.Dim(0, "항목", {"T1": "등록외국인"}),
    d.Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"}),
    d.Dim(2, "국적별", {"0": "계", "1": "베트남", "2": "중국", "3": "태국"}),
]


@pytest.fixture
def nation(computed, fake_table, monkeypatch):
    from app.services.ask import ask_session

    fake_table["tables"]["NAT"] = (NATION, 1, "시도")
    fake_table["units"]["NAT"] = ("명", True)

    async def build_nat(tbl_id, org_id, question, parsed, step, forced=None, slots=None, **k):
        return d.build("NAT", question, parsed, forced, slots)

    async def answer(q, trace, question):
        result = {"status": "ok", "value": 7, "unit": "명", "year": 2024}
        return {"status": "ok", "result": result, "parsed": q}

    monkeypatch.setattr(d, "_build", build_nat)
    monkeypatch.setattr(qa.service, "answer", answer)
    spec = {"method": "lookup", "sources": [{"table": "NAT"}]}
    monkeypatch.setattr(indicators, "spec", lambda n: spec)
    q = {**BASE, "regions": ["전국"], "year": 2024, "indicator": None}

    def run(phrase, **k):
        trace: dict = {}
        got = asyncio.run(
            ask_session._same_table_side(phrase, "등록 외국인", q, "value", trace, **k)
        )
        return got, trace["cross_sides"][-1]

    return run


SAME_TABLE_KEYS = {"phrase", "same_table", "status", "leftover", "cells", "why", "unit", "options"}


@pytest.mark.needs_data
@pytest.mark.parametrize("phrase", ["베트남 사람", "태국 국적자", "중국인", "베트남 출신"])
def test_same_table_counts_when_every_word_is_a_cell(nation, phrase) -> None:
    got, rec = nation(phrase)
    assert got and got["value"] == 7 and got["indicator"] == phrase
    assert rec["status"] == "ok" and rec["leftover"] == [] and rec["same_table"] == "NAT"
    assert set(rec) == SAME_TABLE_KEYS and rec["unit"] == "명"


@pytest.mark.parametrize(
    "phrase, left",
    [("태국 출신 결혼이민자", "결혼이민자"), ("중국 유학생", "유학생"), ("태국 근로자", "근로자")],
)
def test_same_table_blocks_word_without_cell(nation, phrase, left) -> None:
    got, rec = nation(phrase)
    assert got is None
    assert rec["status"] == "uncovered" and rec["leftover"] == [left]
    assert rec["cells"] and rec["why"] == f"질문의 조건 '{left}'을 표의 칸에 반영할 수 없음"
    assert rec["options"]["국적별"] == ["계", "베트남", "중국", "태국"]
    assert "행정구역별" not in rec["options"]
    assert set(rec) == SAME_TABLE_KEYS


def test_same_table_blocks_target_alone(nation) -> None:
    got, rec = nation("결혼이민자")
    assert got is None and rec["status"] in ("uncovered", "no_cell") and rec["leftover"]


@pytest.mark.needs_data
def test_same_table_judges_only_given_phrase(nation) -> None:
    got, rec = nation("베트남", table="NAT")
    assert got and rec["status"] == "ok"


def test_leftover_words_drop_fillers_only() -> None:
    from app.services.ask import ask_session

    assert ask_session._leftover_words("베트남 출신 결혼이민자") == ["베트남", "결혼이민자"]
    assert ask_session._leftover_words("베트남 국적자 수") == ["베트남"]
    assert ask_session._leftover_words("버스 타고 학교 가는 사람") == ["버스", "타고", "통학"]
    assert ask_session._leftover_words("고등학교 다니는 학생") == ["고등학교", "다니는", "학생"]


@pytest.mark.needs_data
def test_same_table_unit_not_count_is_its_own_status(nation, monkeypatch) -> None:
    async def percent(q, trace, question):
        result = {"status": "ok", "value": 12.5, "unit": "%", "year": 2024}
        return {"status": "ok", "result": result, "parsed": q}

    monkeypatch.setattr(qa.service, "answer", percent)
    got, rec = nation("베트남 사람")
    assert got is None
    assert rec["status"] == "not_count"
    assert rec["cells"] == ["베트남"] and rec["leftover"] == [] and rec["unit"] == "%"
    assert rec["why"] == "건수 · 인원이 아닌 값 (%)" and set(rec) == SAME_TABLE_KEYS


REMARRY = [d.Dim(0, "항목", {"H": "남편", "W": "아내"})]


@pytest.mark.parametrize(
    "items, words, why",
    [
        (["재혼"], ["시도별 평균재혼연령", None], None),
        (["미혼"], ["시도별 평균재혼연령", None], "질문의 조건 '미혼'을 표의 칸에 반영할 수 없음"),
        (["재혼"], None, "질문의 조건 '재혼'을 표의 칸에 반영할 수 없음"),
    ],
)
def test_item_in_table_name_is_covered(items, words, why) -> None:
    slots = {"conditions": {"items": items}}
    if words is not None:
        slots["table_words"] = words
    plan = d.Plan(pick={0: "W"})
    assert d.uncovered(slots, plan, REMARRY, {"type": "trend"}) == why


def test_ratio_name_says_whole_part_and_ratio() -> None:
    assert d._ratio_name("1인가구(20세이상 인구) 수", "70세 이상") == (
        "1인가구(20세이상 인구) 중 70세 이상 비율"
    )
    assert d._ratio_name("1인가구 여자 수", "여자") == "1인가구 중 여자 비율"
    assert d._ratio_name("1인 가구 중 70세 이상 비율", "70세 이상") == "1인 가구 중 70세 이상 비율"
    # 이름이 분자를 말하지 않으면 넣는다 (1인 가구 전체의 비율로 읽히지 않게)
    assert d._ratio_name("1인 가구 비율", "70세 이상") == "1인 가구 중 70세 이상 비율"
    assert d._ratio_name("저체중아 비율", "저체중아(2.5kg 미만)") == "저체중아 비율"


def test_ratio_spec_is_named_as_ratio() -> None:
    spec = build("서울 1인 가구 중 여성 비율", indicator="2020년 서울", sex="여")
    assert spec["kind"] == "ratio" and spec["name"].endswith("비율")
    assert "수" not in spec["name"].split()


@pytest.mark.needs_data
def test_handoff_keeps_priority_for_a_count_with_a_survey_age(computed, fake_table) -> None:
    fake_table["tables"]["DT_1PL1502"] = (
        [d.Dim(0, "항목", {"T00": "통근 인구"}), ONE_PERSON[1]],
        1,
        "시군구",
    )
    fake_table["units"]["DT_1PL1502"] = ("명", True)
    candidates = [
        _cand("A", 1, picked=True, checks={"year": True}, tbl_nm="통근 통학 인구(12세 이상)"),
        _cand("B", 2, checks={"year": True}, tbl_nm="통근 여부별 인구"),
    ]
    trace: dict = {}
    question = "2020년 서울 통근 인구 몇 명"
    parsed = {**BASE, "indicator": "통근 인구"}
    res = asyncio.run(d.compute_from_handoff(question, parsed, _found(candidates), trace))
    assert res["status"] == "ok" and sorted(computed["tried"]) == ["A", "B"]
    assert trace["handoff"]["used"]["tbl_id"] == "A"


def test_projection_answer_says_it_is_an_estimate(fake_table: dict) -> None:
    fake_table["projection"].add("DT_1PL1502")
    spec = build("2040년 서울 1인 가구 수", year=2040)
    assert spec["answer_note"] == d.PROJECTION_ANSWER
    result = {"status": "ok", "indicator": "1인 가구", "unit": "가구", "value": 1842002}
    result.update(year=2040, region="서울특별시", answer_note=spec["answer_note"])
    text = qa.summary(result)
    assert text.endswith("1,842,002가구입니다. " + d.PROJECTION_ANSWER)


def test_ratio_whole_target_drops_question_age() -> None:
    u = {"conditions": {"region": "서울"}, "age": {"expr": "70세 이상", "lo": 70, "hi": None}}
    assert d._target_understanding(u, {"span": "전체 1인 가구", "unsaid_age": True})["age"] is None
    kept = d._target_understanding(u, {"span": "70세 이상 1인 가구"})
    assert kept["age"]["lo"] == 70


@pytest.mark.parametrize(
    ("table", "question", "kind", "fits"),
    [
        ("통근 통학 인구(12세 이상)", "2020년 서울 통근 인구 몇 명", "value", True),
        ("통근 통학 인구(12세 이상)", "서울 통근 인구 추이", "trend", True),
        ("1인가구(65세 이상)", "1인 가구 중 70세 이상 비율", "value", False),
        ("1인가구(65세 이상)", "전체 1인 가구 수", "value", False),
        ("1인가구(65세 이상)", "전체 1인 가구 연령별 구성", "composition", False),
        ("1인가구(65세 이상)", "노인 1인 가구 중 여성 비율", "value", True),
        ("1인가구(65세 이상)", "65세 넘은 1인 가구 중 여성 비율", "value", True),
    ],
)
def test_cached_plan_on_age_limited_table_checks_question_scope(
    monkeypatch, table, question, kind, fits
) -> None:
    async def find(key):
        return [{"id": 1, "tbl_id": "DT_LIMITED", "forced": {}, "words": []}]

    used = []
    built = []

    async def build_(tbl_id, *args):
        built.append(tbl_id)
        return {"name": "지표", "kind": "count", "cells": []}, None

    async def answer_(*args):
        return {"status": "ok", "result": {"value": 1}}

    async def mark_used(id_):
        used.append(id_)

    monkeypatch.setattr(d.plan_cache, "key_of", lambda parsed: ("k", question))
    monkeypatch.setattr(d.plan_cache, "find", find)
    monkeypatch.setattr(d.plan_cache, "used", mark_used)
    monkeypatch.setattr(lookup, "_table", lambda t: {"tbl_nm": table})
    monkeypatch.setattr(d, "_build", build_)
    monkeypatch.setattr(qa.service, "answer", answer_)
    trace: dict = {}
    res = asyncio.run(d.cached_answer(question, {**BASE, "type": kind}, trace))
    if fits:
        # 쓴 항목 표시(plan_cache.used)는 답 판정을 통과한 뒤 (finish_plan_cache)
        assert res["status"] == "ok" and built == ["DT_LIMITED"] and used == []
        assert trace["plan_cache"] == {"hit": 1, "tbl_id": "DT_LIMITED"}
    else:
        assert res is None and built == [] and used == []
        assert "65세 이상만 집계" in trace["dynamic"][0]["skip"]


@pytest.mark.needs_data
@pytest.mark.parametrize("flag", ["X", "-"])
def test_cached_answer_keeps_suppression_for_matching_table(monkeypatch, flag: str) -> None:
    primary, fallback = "DT_1PL1502", "DT_FALLBACK"

    async def find(key):
        return [{"id": 1, "tbl_id": primary}, {"id": 2, "tbl_id": fallback}]

    used = []
    built = []

    async def mark_used(plan_id):
        used.append(plan_id)

    async def build_(tbl_id, *args):
        built.append(tbl_id)
        return {
            "name": "1인 가구 수",
            "kind": "count",
            "cells": "1인가구",
            "sources": [{"table": tbl_id}],
        }, None

    async def answer_(parsed, *_args):
        tbl_id = parsed["dynamic_spec"]["sources"][0]["table"]
        if tbl_id == primary:
            lookup.EMPTY_FLAGS.get().append(flag)
            return {"status": "ok", "result": {"value": None}}
        return {"status": "ok", "result": {"value": 100}}

    monkeypatch.setattr(d.plan_cache, "key_of", lambda parsed: ("k", "1인 가구 수"))
    monkeypatch.setattr(d.plan_cache, "find", find)
    monkeypatch.setattr(d.plan_cache, "used", mark_used)
    monkeypatch.setattr(
        lookup,
        "_table",
        lambda tbl_id: {"tbl_nm": "성 및 연령별 1인가구", "org_nm": "KOSIS", "basis": ""},
    )
    monkeypatch.setattr(indicators, "kosis_url", lambda tbl_id: f"https://kosis.kr/{tbl_id}")
    monkeypatch.setattr(d, "_build", build_)
    monkeypatch.setattr(qa.service, "answer", answer_)

    trace: dict = {}
    res = asyncio.run(d.cached_answer("2020년 서울 1인 가구 수", BASE, trace))
    if flag == "X":
        assert res["status"] == "missing_data" and res["result"]["suppressed"]
        assert res["result"]["tbl_id"] == primary and "value" not in res["result"]
        assert built == [primary] and used == []
        assert res["trace"]["plan_cache"] == {"hit": 1, "tbl_id": primary}
    else:
        assert res["status"] == "ok" and res["result"]["value"] == 100
        assert built == [primary, fallback] and used == []
        assert res["trace"]["plan_cache"] == {"hit": 2, "tbl_id": fallback}


def test_cell_name_unit_wins_over_count_unit() -> None:
    dims = [
        d.Dim(0, "항목", {"T1": "가구", "T2": "전세금 평균(만원)"}),
        d.Dim(1, "거처의 종류별", {"0": "계", "1": "아파트"}),
    ]
    assert d._name_unit(d.Plan(pick={0: "T2", 1: "1"}), dims, "가구") == "만원"
    assert d._name_unit(d.Plan(pick={0: "T1", 1: "1"}), dims, "가구") == "가구"
    assert d._name_unit(d.Plan(pick={0: "T2"}), dims, "%") == "%"


def test_housing_amount_builds_a_monetary_indicator(fake_table, monkeypatch) -> None:
    table = "DT_1PI2015"
    item = d.Dim(0, "항목", {"T1": "가구", "T2": "전세금 평균(만원)"})
    dwelling = d.Dim(2, "거처의 종류별", {"0": "계", "1": "아파트"})
    fake_table["tables"][table] = ([item, ONE_PERSON[1], dwelling], 1, "시군구")
    fake_table["units"][table] = ("가구", True)
    monkeypatch.setattr(lookup, "_table", lambda _: {"tbl_nm": "점유형태별 가구"})
    question = "2020년 서울 아파트 전세금 평균"
    parsed = {**BASE, "indicator": "전세금 평균", "term": "전세금 평균"}
    spec, reason = d.build(table, question, parsed, forced={0: "T2", 2: "1"})
    assert spec is not None, reason
    assert (spec["unit"], spec["kind"]) == ("만원", "value")


def test_cell_llm_still_called_when_binding_retry_fails(cell_llm, monkeypatch) -> None:
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "binding_use", True)
    cell_llm["reply"] = {"fits": "예", "reason": "r", "picks": {"항목": "1"}}
    u = _understanding(target="해외 유학생")
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "partial"})]
    trace: dict = {}
    res = asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands, u), trace))
    assert res is not None and res["status"] == "ok"
    assert cell_llm["groups"] is not None  # LLM을 불렀다


def test_rank_dim_matches_axis_by_synonym_and_stops_when_unmatched() -> None:
    # 질문 이해가 '나라'를, 재계획이 '학력'을 축으로 적어도 표 분류 이름(국적 · 교육정도)에 잇는다
    nat = d.Dim(3, "국적(지역)별", {"0": "계", "1": "베트남", "2": "중국"})
    edu = d.Dim(2, "교육정도별", {"0": "계", "1": "초졸", "2": "대졸"})
    items = d.Dim(0, "항목", {"T": "등록외국인"})
    assert (
        d._rank_dim("어느 나라 사람이 제일 많아?", [items, nat, edu], None, "", axis="나라") is nat
    )
    assert d._rank_dim("q", [items, nat, edu], None, "", axis="학력") is edu
    assert d._rank_dim("q", [items, nat, edu], None, "", axis="국적별") is nat  # '별'은 떼고 본다
    # 축에 맞는 분류가 없으면 None: 질문 글자 매칭으로도 떨어지지 않는다
    assert d._rank_dim("국적별로 많은 순서", [items, nat], None, "", axis="종교") is None


def test_choose_does_not_fall_back_to_region_rank_when_axis_is_unmatched() -> None:
    region = d.Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시", "21": "부산광역시"})
    nat = d.Dim(2, "국적(지역)별", {"0": "계", "1": "베트남", "2": "중국"})
    items = d.Dim(0, "항목", {"T": "등록외국인"})
    p = {**BASE, "regions": ["전국"], "type": "rank", "top": 3}
    plan, why = d.choose(
        "어느 종교가 제일 많아?", {**p, "rank_axis": "종교"}, [items, region, nat], 1
    )
    assert plan is None and why == d.AXIS_UNMATCHED.format(axis="종교")
    plan, why = d.choose(
        "어느 나라 사람이 제일 많아?", {**p, "rank_axis": "나라"}, [items, region, nat], 1
    )
    assert plan is not None and plan.multi and plan.multi[0] == nat.no


def test_ratio_with_same_numerator_and_denominator_is_refused() -> None:
    items = d.Dim(0, "항목", {"T1": "평균초혼연령"})
    sex = d.Dim(1, "성별", {"1": "남편", "2": "아내"})
    plan = d.Plan(pick={0: "T1", 1: "2"}, matched={1: "2"})
    plan.sex_dim = sex
    src = {"table": "X", "item_id": "T1", "filters": {}}
    spec, why = d._ratio({"name": "비율"}, src, plan, [items, sex], {"sex": "여"})
    assert spec is None and "같은 칸" in why


def test_binding_many_cells_answers_first_candidate_and_keeps_options(
    computed, fake_table, monkeypatch
) -> None:
    """규칙이 못 고른 표에서 칸잇기가 '질문이 가리킨 칸이 여럿'만 남기면 되묻지 않고(11/27 세진)
    첫 후보 칸으로 답하며 후보를 settled 에 남긴다 (판정이 거절하면 repick 이 나머지를 돈다)"""
    from app.core.config import get_settings
    from app.services.table_binding import binding

    monkeypatch.setattr(get_settings(), "binding_use", True)
    computed["fail"] = {"A"}
    fake_table["tables"]["A"] = (ONE_PERSON, 1, "시군구")
    items = ONE_PERSON[0]
    many = binding._askable("항목", "남자, 여자", "칸이 여럿 (되묻기)", items, ["T10", "T20"], True)
    monkeypatch.setattr(binding, "bind", lambda *a, **k: binding.Binding("A", unbound=[many]))
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "partial"})]
    trace: dict = {}
    res = asyncio.run(d.compute_from_handoff(Q1, BASE, _found(cands), trace))
    assert res["status"] == "ok" and not res.get("clarification")
    settled = res["result"]["settled"]
    assert settled[-1]["dim_no"] == 0 and settled[-1]["chosen"] == "T10"
    assert [n for _, n in settled[-1]["options"]] == ["남자", "여자"]
    step = next(s for s in trace["dynamic"] if s.get("tbl_id") == "A" and s.get("first_option"))
    assert step["by"] == "binding+first" and step["first_option"].startswith("항목: 남자")


@pytest.mark.parametrize(
    ("item", "cell", "covered"),
    [
        # 11/28 변형셋 P-093: 조사 · 끝말이 달라 맞는 칸을 고르고도 표를 버렸다
        ("미성년 자녀가 없는", "미성년자녀-없음", True),
        ("부부와 미혼 형제자매", "1세대가구_부부+미혼형제자매", True),
        ("미성년 자녀가 없는", "이혼건수-계", False),
        ("미성년 자녀가 1명", "미성년자녀-없음", False),
        ("미성년 자녀가 3명", "미성년자녀-3명", True),
        ("미성년 자녀가 세 명", "미성년자녀-3명", True),
        ("미성년 자녀가 3명", "미성년자녀-3명 이상", False),
        ("미성년 자녀가 2명", "미성년자녀-20명", False),
        ("미성년 자녀가 3명 이상", "미성년자녀-3명 이상", True),
        ("같이 산 지 7년 6개월", "7년", False),  # 칸에 없는 낱말('6개월')이 있다
        ("외국인 남편", "한국인 남편+외국인 아내", False),  # 낱말이 흩어져 있다
    ],
)
def test_condition_words_in_picked_cell(item: str, cell: str, covered: bool) -> None:
    assert d._words_in_cells(item, [cell]) is covered


@pytest.mark.parametrize("by", [None, "cells_by_binding", "cells_by_llm"])
def test_child_count_mismatch_is_rejected_after_cell_selection(by) -> None:
    dim = d.Dim(0, "항목", {"exact": "미성년자녀-3명", "band": "미성년자녀-3명이상"})
    question = "2025년 서울 미성년 자녀가 3명인 부부의 이혼 건수"
    slots = {by: True} if by else None
    for code, covered in (("exact", True), ("band", False)):
        plan = d.Plan(pick={0: code}, matched={0: code})
        failure = d.uncovered(slots, plan, [dim], BASE, question=question)
        assert (failure is None) is covered


def test_child_count_uses_the_tables_own_item_labels() -> None:
    title = "시도/미성년자녀수별 이혼"
    dims = [
        d.Dim(0, "항목", {"total": "이혼건수-계", "none": "미성년자녀-없음", "band": "3명이상"})
    ]
    assert d._text_hits("미성년 자녀가 3명인 부부의 이혼 건수", dims, set(), title) == {}
    assert d._text_hits("미성년 자녀가 3명 이상인 부부의 이혼 건수", dims, set(), title) == {
        0: ["band"],
    }
    q = "작년 이혼 부부 중 미성년 자녀가 없는 비율"
    assert d._text_hits(q, dims, set(), title) == {0: ["none"]}
    assert qa.resolved_ages(q) == []


def test_ratio_name_uses_whole_when_part_is_the_only_word() -> None:
    assert d._ratio_name("미성년자녀-없음", "미성년자녀-없음", "이혼건수") == (
        "이혼건수 중 미성년자녀-없음 비율"
    )
    assert d._ratio_name("1인 가구 수", "여자") == "1인 가구 중 여자 비율"


def test_age_notice_is_removed_when_ages_were_ignored() -> None:
    line = "'미성년'은(는) 0~18세으로 계산했습니다 (민법 19세 미만)"
    assert d.AGE_NOTICE.sub("", line) == ""
    assert d.AGE_NOTICE.sub("", f"표 안내. {line}") == "표 안내"


PET_ITEMS = {
    "T00": "가구-계",
    "T10": "반려동물미보유가구-계",
    "T20": "반려동물보유가구-계",
    "T30": "단일-계",
    "T31": "단일-개",
    "T32": "단일-고양이",
    "T33": "단일-기타",
    "T40": "복합-개+고양이",
    "T41": "복합-개+기타",
    "T42": "복합-고양이+기타",
    "T43": "복합-개+고양이+기타",
    "T44": "복합-계",
}
DOG_CELLS = ["T31", "T40", "T41", "T43"]
CAT_CELLS = ["T32", "T40", "T42", "T43"]


@pytest.fixture
def pet_table(monkeypatch, fake_table) -> str:
    """DT_1PH2011 「거처의종류별/반려동물보유유형별가구-시도」의 항목 칸"""
    table = "DT_PET"
    dims = [
        d.Dim(0, "항목", PET_ITEMS),
        d.Dim(1, "행정구역별(시도)", {"00": "전국", "11": "서울특별시"}),
        d.Dim(2, "거처의 종류별", {"00": "계", "10": "주택"}),
    ]
    fake_table["tables"][table] = (dims, 1, "시도")
    fake_table["units"][table] = ("가구", True)
    title = "거처의종류별/반려동물보유유형별가구-시도"
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: {"tbl_nm": title})
    return table


def _pet(table: str, question: str):
    parsed = {**BASE, "indicator": question, "regions": [], "year": None}
    return d.build(table, question, parsed)


def test_unit_word_does_not_pick_the_total_over_the_asked_cells(pet_table) -> None:
    """표가 세는 대상('가구')으로만 잡은 합계 칸은, 다른 말이 칸을 가리키면 고르지 않는다"""
    spec, _ = _pet(pet_table, "2020년 전국 가구 수")
    assert spec["sources"][0]["item_id"] == "T00"  # 단위만 말했으면 합계 그대로
    spec, _ = _pet(pet_table, "반려동물 보유 가구 수")
    assert spec["sources"][0]["item_id"] == "T20"
    spec, why = _pet(pet_table, "반려동물 키우는 가구 수")
    assert spec is None and cell_pick.needs_llm(why)  # 합계 대신 칸 고르기 LLM 으로 넘긴다
    spec, _ = _pet(pet_table, "단일 고양이 가구 수")  # 칸 이름을 그대로 말하면 그 칸
    assert spec["sources"][0]["item_id"] == "T32"


@pytest.mark.parametrize(
    ("question", "cells", "name"),
    [
        ("고양이 키우는 가구 수", CAT_CELLS, "고양이 보유 가구"),
        ("개 키우는 가구", DOG_CELLS, "개 보유 가구"),
        ("강아지 키우는 가구 수", DOG_CELLS, "개 보유 가구"),  # 일상어 → 표의 말
        ("강아지 가구별 반려동물 보유 현황", DOG_CELLS, "개 보유 가구"),  # 계획이 바꿔 쓴 질문
    ],
)
def test_word_in_several_leaf_cells_sums_them(pet_table, question, cells, name) -> None:
    """한 마리만 · 여러 마리를 키우는 가구를 나눈 표: 그 말을 가진 끝 칸을 모두 더해야 그 대상
    전체다"""
    spec, why = _pet(pet_table, question)
    assert spec is not None, why
    assert spec["parts_op"]["op"] == "sum" and spec["parts_op"]["codes"] == cells
    assert spec["name"] == name and spec["parts_op"]["word"] == name.split()[0]


PET_EITHER = ["T31", "T32", "T40", "T41", "T42", "T43"]


@pytest.mark.parametrize(
    "question",
    ["개나 고양이 기르는 가구 수", "반려견 또는 반려묘 있는 가구는", "고양이나 개 키우는 가구"],
)
def test_either_word_sums_both_cells_once(pet_table, question) -> None:
    """'A나 B': 두 말이 든 끝 칸의 합집합 (둘 다 든 칸은 한 번)"""
    spec, why = _pet(pet_table, question)
    assert spec is not None, why
    assert spec["parts_op"]["op"] == "sum" and spec["parts_op"]["codes"] == PET_EITHER
    assert "또는" in spec["name"]


def test_either_needs_the_joining_word() -> None:
    assert {"개", "고양이"} & d._or_joined("강아지나 고양이 키우는 집")
    assert "고양이" in d._or_joined("고양이나 개")
    assert d._or_joined("개와 고양이 키우는 집") == set()
    assert "얼마" in d._or_joined("개 키우는 집 얼마나 돼")  # 칸이 없는 말이라 쓰이지 않는다


def test_either_items_bind_to_one_cell_group(pet_table) -> None:
    """칸 잇기: '강아지' · '고양이' 조건을 칸 묶음 하나로 (따로 이어 같은 분류가 갈리지 않게)"""
    from app.services.table_binding import binding

    q = "개나 고양이 기르는 가구 수"
    parsed = {**BASE, "indicator": q, "regions": [], "year": None}
    slots = {"conditions": {"items": ["강아지", "고양이"], "classes": []}}
    b = binding.bind(pet_table, q, parsed, slots)
    assert b.status == binding.BOUND, b.to_dict()
    group = [x for x in b.bound if x.cond == "item"]
    assert len(group) == 1 and group[0].codes == PET_EITHER


def test_everyday_condition_word_is_checked_in_table_words(pet_table) -> None:
    """조건 뽑기가 일상어('강아지')를 조건으로 남겨도 표의 말('개')로 고른 칸에 들어 있으면
    반영한 조건이다 ('질문의 조건 '강아지'을 표의 칸에 반영할 수 없음'으로 거절하지 않는다)"""
    question = "2020년 서울 강아지 키우는 집"
    parsed = {**BASE, "indicator": question, "regions": [], "year": None}
    slots = {"conditions": {"items": ["강아지"]}}
    spec, why = d.build(pet_table, question, parsed, slots=slots)
    assert spec is not None, why
    assert spec["parts_op"]["codes"] == DOG_CELLS


def test_summed_answer_keeps_its_cells_to_spot_the_same_cells(pet_table, monkeypatch) -> None:
    """칸 여럿을 더한 값도 계산에 쓴 칸을 남긴다: 두 지표가 같은 칸들을 더했으면 같은 값을 두
    지표의 답으로 내지 않는다 (칸 하나 값과 같은 검사)"""
    from app.services.calculation import multi_indicator

    def value(spec, region, year, sex="계", ages=None):
        code = spec["sources"][0]["item_id"]
        cell = {"table": pet_table, "region_code": "00", "filters": {"item_id": [code]}}
        base = {"status": "ok", "unit": "가구", "region": "전국", "source": "출처", "basis": "기준"}
        return {**base, "value": 10, "tbl_id": pet_table, "url": "u", "source_cell": cell}

    monkeypatch.setattr(lookup, "value", value)
    p = {**BASE, "regions": [], "year": 2020}
    spec, why = _pet(pet_table, "강아지 키우는 가구 수")
    assert spec is not None, why
    dog = d.parts_answer(p, spec, "강아지 키우는 가구 수")
    cells = dog["result"]["source_cell"]["cells"]
    assert [c["filters"]["item_id"] for c in cells] == [[c] for c in DOG_CELLS]
    same = d.parts_answer(p, spec, "개 키우는 가구 수")
    ok = [({"span": "강아지 키우는 집"}, dog), ({"span": "개 키우는 집"}, same)]
    kept, failed = multi_indicator._distinct_cells(ok, [])
    assert [t["span"] for t, _ in kept] == ["강아지 키우는 집"]
    assert failed[0]["span"] == "개 키우는 집"


def test_counting_word_is_not_a_category(pet_table) -> None:
    spec, _ = _pet(pet_table, "가구 몇 개야")
    assert spec["sources"][0]["item_id"] == "T00" and "parts_op" not in spec


TENURE = d.Dim(
    0,
    "항목",
    {
        "T10": "1인가구-계",
        "T11": "자기집",
        "T12": "전세(월세 없음)",
        "T13": "보증금 있는 월세",
        "T14": "보증금 없는 월세",
        "T15": "사글세",
    },
)


def test_a_cell_named_without_the_word_is_not_that_word() -> None:
    found = d._category_words(
        "1인가구 중 월세로 사는 가구 수", [TENURE], set(), "점유형태별 1인가구"
    )
    assert found == (0, ["T13", "T14"], ["월세"])
    assert d._word_hits("월세 가구 수", TENURE, "점유형태별 1인가구") == ["T13", "T14"]
    assert d._word_hits("전세 가구 수", TENURE, "점유형태별 1인가구") == ["T12"]


def _rent(fake_table, question: str, kind: str = "value"):
    fake_table["tables"]["DT_1PL1502"] = ([TENURE, ONE_PERSON[1]], 1, "시도")
    fake_table["rows"]["rows"] = [(900.0, 1000.0)]
    return d.build("DT_1PL1502", question, {**BASE, "type": kind, "indicator": "1인 가구 수"})[0]


def test_cells_holding_the_asked_word_are_added(fake_table: dict) -> None:
    spec = _rent(fake_table, "2020년 1인가구 중 월세로 사는 가구 수")
    assert spec["parts_op"]["op"] == "sum" and spec["parts_op"]["codes"] == ["T13", "T14"]


def test_cells_are_not_added_when_compared_or_asked_as_a_share(fake_table: dict) -> None:
    more = "2020년 보증금 있는 월세가 보증금 없는 월세보다 몇 가구 많아?"
    assert _rent(fake_table, more, "compare")["parts_op"]["op"] == "compare"
    for share in ("2020년 1인가구 중 월세 비율", "2020년 월세 1인가구는 몇 %야?"):
        spec = _rent(fake_table, share)
        assert not spec or (spec.get("parts_op") or {}).get("op") != "sum", share


def test_category_sum_needs_leaves_that_do_not_overlap(pet_table, fake_table) -> None:
    """끝 칸 전부의 합이 분류 합계를 넘으면(복수응답처럼 겹치면) 더하지 않는다"""
    fake_table["rows"]["rows"] = [(30.0, 20.0)]  # 끝 칸 합 > 합계
    spec, why = _pet(pet_table, "고양이 키우는 가구 수")
    assert spec is None and "겹쳐" in why


def test_category_sum_needs_a_whole_to_check_against(monkeypatch, fake_table) -> None:
    table = "DT_NO_WHOLE"
    items = {k: v for k, v in PET_ITEMS.items() if k != "T00"}
    fake_table["tables"][table] = ([d.Dim(0, "항목", items)], None, "전국")
    fake_table["units"][table] = ("가구", True)
    title = "반려동물보유유형별가구-시도"
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: {"tbl_nm": title})
    spec, why = _pet(table, "고양이 키우는 가구 수")
    assert spec is None and "합계 칸이 없음" in why


def test_unit_class_of_the_table_is_not_a_split(pet_table) -> None:
    """조건 뽑기가 표가 세는 대상('가구')을 분류로 적어도 나눠 보기 요청이 아니다"""
    parsed = {**BASE, "indicator": "고양이 키우는 가구 수", "regions": [], "year": None}
    slots = {"conditions": {"items": ["고양이"], "classes": ["가구"]}}
    spec, why = d.build(pet_table, "고양이 키우는 가구 수", parsed, None, slots)
    assert spec is not None, why
    assert spec["parts_op"]["codes"] == CAT_CELLS


def test_split_target_keeps_its_own_items() -> None:
    """질문 전체의 항목 중 이 지표의 말에 든 것은 그 지표의 조건으로 남긴다"""
    u = {"conditions": {"items": ["강아지", "고양이"], "classes": ["가구"]}}
    got = d._target_understanding(u, {"span": "강아지 키우는 집"})["conditions"]
    assert got["items"] == ["강아지"] and got["classes"] == []


def test_settle_without_total_answers_first_candidate() -> None:
    """같은 종류의 칸 여럿 + 합계 칸 없음: 표를 건너뛰지 않고 첫 후보 + settled (11/27 세진)"""
    stay = d.Dim(1, "거주기간별", {"1": "10~15년", "2": "15~20년", "3": "20년 이상"})
    plan = d.Plan(pick={0: "T1"})
    why = d._settle(plan, stay, ["1", "2", "3"], "표", None)
    assert why is None and plan.pick[1] == "1"
    assert plan.settled[1] == [("1", "10~15년"), ("2", "15~20년"), ("3", "20년 이상")]
    assert "첫 후보" in plan.defaults[-1] and "10~15년" in plan.defaults[-1]


def test_age_limited_title_but_cells_below_the_age_are_not_limited(monkeypatch) -> None:
    """이름은 '고령자(65세이상) 가구'여도 '65세이상 없음' 칸이 있으면 65세 미만까지 센 표"""
    items = {"T0": "일반가구_계", "T1": "가구원 모두 65세이상", "T3": "가구원 65세이상 없음"}
    dims = [d.Dim(0, "항목", items), d.Dim(1, "행정구역별", {"00": "전국"})]
    monkeypatch.setattr(d, "schema", lambda tbl_id: (dims, 1, "시군구"))
    assert d.counts_below_age("DT_X", "65세이상")
    only = [d.Dim(0, "항목", {"T1": "가구원 모두 65세이상"}), dims[1]]
    monkeypatch.setattr(d, "schema", lambda tbl_id: (only, 1, "시군구"))
    assert not d.counts_below_age("DT_X", "65세이상")


def test_ratio_name_drops_every_word_of_a_multiword_part() -> None:
    name = d._ratio_name("가구원 모두 65세이상", "가구원 모두 65세이상", "일반가구")
    assert name == "일반가구 중 가구원 모두 65세이상 비율"
    assert d._ratio_name("서울 1인가구 수", "1인가구", "일반가구") == "서울 중 1인가구 비율"


def test_longer_overlap_points_at_one_cell_not_a_sum() -> None:
    """'외국인 아내와의 이혼'의 '외국인'은 두 칸에 있지만 질문은 '외국인 아내'까지 겹치는 칸 하나를
    가리킨다: 두 칸을 더하지 않는다. 겹침이 낱말뿐이면(고양이) 지금처럼 더한다"""
    names = ["외국인 아내의 이혼", "외국인 남편의 이혼"]
    assert d._points_fewer("외국인 아내와의 이혼 건수", "외국인", names)
    assert not d._points_fewer("외국인과의 이혼 건수", "외국인", names)
    cats = ["단일-고양이", "복합-개+고양이", "복합-고양이+기타"]
    assert not d._points_fewer("고양이 키우는 가구 수", "고양이", cats)
    items = {"T10": "외국인 아내의 이혼", "T20": "외국인 남편의 이혼"}
    dims = [d.Dim(0, "항목", items), d.Dim(1, "이혼종류별", {"00": "계", "10": "협의이혼"})]
    q = "외국인 아내와의 이혼 건수"
    assert d._category_words(q, dims, set(), "이혼종류별 외국인과의 이혼") is None


def _name(dims: list, matched: dict, tbl_nm: str, parsed: dict | None = None) -> str:
    plan = d.Plan(pick=dict(matched), matched=dict(matched))
    return d._plain_name(parsed or {}, dims, dims, plan, True, False, "건", "", False, tbl_nm)[0]


def test_grand_total_cell_is_not_a_name() -> None:
    """항목 분류가 연령인 표의 '아내의 연령-총계'는 그 분류 전체다: 이름에 넣지 않는다"""
    dims = [
        d.Dim(0, "항목", {"T01": "아내의 연령-총계", "T02": "15세 미만"}),
        d.Dim(1, "외국인 아내의 국적별", {"0000": "계", "1151": "베트남"}),
    ]
    tbl = "연령(5세)/외국인 아내의 국적별 이혼"
    assert "연령" not in _name(dims, {0: "T01", 1: "0000"}, tbl)
    assert _name(dims, {0: "T01", 1: "0000"}, tbl, {"indicator": "이혼 건수"}) == "이혼 건수"


def test_count_name_does_not_repeat_the_event() -> None:
    """칸 이름이 이미 그 일('외국인 아내의 이혼')로 끝나면 표 대상('외국인과의 이혼')을 또 붙이지
    않는다"""
    dims = [
        d.Dim(0, "항목", {"T10": "외국인 아내의 이혼", "T20": "외국인 남편의 이혼"}),
        d.Dim(1, "이혼종류별", {"00": "계", "10": "협의이혼"}),
    ]
    name = _name(dims, {0: "T10", 1: "00"}, "이혼종류별 외국인과의 이혼")
    assert name == "외국인 아내의 이혼 건수"


def _named(dims: list, matched: dict, tbl_nm: str, unit: str) -> str:
    plan = d.Plan(pick=dict(matched), matched=dict(matched))
    named = [x for x in dims if x.no in matched]
    return d._plain_name({}, named, dims, plan, True, False, unit, "", False, tbl_nm)[0]


def test_nation_cell_names_whose_nation() -> None:
    """국적 분류의 칸('베트남')만 이름에 두면 무엇의 국적인지 빠진다
    ('베트남 혼인 건수' · '태국 수'). 칸 이름 뒤에
    '국적'과 그 국적의 주인(분류 이름의 'OO의' · 표가 세는 대상)을 붙인다"""
    wife = [
        d.Dim(0, "항목", {"T01": "혼인"}),
        d.Dim(1, "외국인 아내의 국적별", {"0000": "계", "1151": "베트남"}),
        d.Dim(2, "한국인 남편의 혼인종류별", {"00": "총계", "10": "초혼"}),
    ]
    tbl = "한국인 남편의 혼인종류/외국인 아내의 국적별 혼인"
    assert _named(wife, {1: "1151"}, tbl, "건") == "베트남 국적 외국인 아내 혼인 건수"
    # 계를 고르면 지금처럼 분류의 주인만 ('외국인 아내 혼인 건수' 쪽 규칙은 그대로)
    assert "국적" not in _named(wife, {1: "0000"}, tbl, "건")
    stay = [d.Dim(0, "항목", {"T1": "인원"}), d.Dim(1, "국가별", {"0": "계", "1": "태국"})]
    assert _named(stay, {1: "1"}, "국가별 불법체류 외국인 현황", "명") == (
        "태국 국적 불법체류 외국인 수"
    )
    # 'OO의'가 없는 건수 표는 표 대상이 일('혼인')이라 주인 없이 '베트남 국적'만
    nation = [d.Dim(0, "항목", {"T1": "건수"}), d.Dim(1, "국적별", {"0": "계", "1": "태국"})]
    assert _named(nation, {1: "1"}, "국적별 혼인", "건") == "태국 국적 혼인 건수"
    # '국적(지역)별' 분류도 국적이다 ('중국 수'가 아니라)
    region = [d.Dim(0, "항목", {"T1": "인원"}), d.Dim(1, "국적(지역)별", {"0": "계", "1": "중국"})]
    assert _named(region, {1: "1"}, "국적(지역)별 결혼이민자 현황", "명") == (
        "중국 국적 결혼이민자 수"
    )
    assert _named(region, {1: "1"}, "국적(지역) 및 월별 외국인 입국자", "명") == (
        "중국 국적 외국인 입국자 수"
    )
    # 항목 분류가 국적인 표: 표 이름의 'OO별'로 분류를 안다
    items = [
        d.Dim(0, "항목", {"T0": "계", "T1": "베트남"}),
        d.Dim(1, "성별", {"0": "계", "1": "남자"}),
    ]
    assert (
        _named(items, {0: "T1"}, "성 및 현재 국적별 외국인-시도", "명") == "베트남 국적 외국인 수"
    )
    # 국적 분류가 아니면 그대로
    kinds = [d.Dim(0, "항목", {"T1": "인원"}), d.Dim(1, "체류자격별", {"0": "계", "1": "유학"})]
    assert _named(kinds, {1: "1"}, "체류자격별 등록외국인 현황", "명") == "유학 수"


def test_stateless_and_unknown_nation_cells() -> None:
    """나라가 아닌 국적 칸은 '국적'을 뒤에 붙이지 않는다: '무국적 국적 등록외국인 수' ·
    '미상 국적 등록외국인 수'가 아니라 '무국적 등록외국인 수' · '국적 미상 등록외국인 수'.
    나라 칸은 지금처럼 '중국 국적 등록외국인 수'"""
    reg = [
        d.Dim(0, "항목", {"T1": "인원"}),
        d.Dim(1, "국적별", {"0": "계", "1": "중국", "2": "무국적", "3": "미상"}),
    ]
    tbl = "국적별 등록외국인 현황"
    assert _named(reg, {1: "1"}, tbl, "명") == "중국 국적 등록외국인 수"
    assert _named(reg, {1: "2"}, tbl, "명") == "무국적 등록외국인 수"
    assert _named(reg, {1: "3"}, tbl, "명") == "국적 미상 등록외국인 수"
    # 주인이 없는 건수 표에서도 '미상 국적'이 아니라 '국적 미상'
    nation = [d.Dim(0, "항목", {"T1": "건수"}), d.Dim(1, "국적별", {"0": "계", "9": "미상"})]
    assert _named(nation, {1: "9"}, "국적별 혼인", "건") == "국적 미상 혼인 건수"


def test_destination_or_birth_country_is_not_nationality() -> None:
    """가는 나라('출국국가') · 태어난 나라('출생국가') · 이전 국적 · 부모의 국적은 세는 사람의
    국적이 아니다: 중국으로 출국한 내국인을 '중국 국적 내국인'으로 쓰지 않는다"""
    out = [d.Dim(0, "항목", {"T1": "출국자"}), d.Dim(1, "출국국가별", {"0": "계", "1": "중국"})]
    assert "국적" not in _named(out, {1: "1"}, "출국국가/목적별 내국인 출국자(연간)", "명")
    born = [d.Dim(0, "항목", {"T1": "인원"}), d.Dim(2, "출생국가", {"0": "계", "1": "중국"})]
    assert "국적" not in _named(born, {2: "1"}, "출생국가", "명")
    # 분류 이름이 그냥 '국가'면 외국인을 세는 표에서만 국적이다
    bare = [d.Dim(0, "항목", {"T1": "출국자"}), d.Dim(1, "국가별", {"0": "계", "1": "중국"})]
    assert "국적" not in _named(bare, {1: "1"}, "국가별 내국인 출국자", "명")
    before = [d.Dim(0, "항목", {"T1": "인원"}), d.Dim(2, "국적별", {"0": "계", "1": "중국"})]
    assert "국적" not in _named(before, {2: "1"}, "이전국적별 한국국적을 취득한 자(계)", "명")
    assert "국적" not in _named(before, {2: "1"}, "부모의 국적별 외국인주민 자녀(계)", "명")
    assert "중국 국적" not in _named(before, {2: "1"}, "한국국적을 취득한 자-혼인 귀화자(계)", "명")
    assert "국적" not in _named(before, {2: "1"}, "국제결혼 가정 자녀(연령별)", "명")
    # 표 대상이 사람이 아니면(일 · 문항) 주인 없이 '중국 국적'만
    visa = [d.Dim(0, "항목", {"T1": "건수"}), d.Dim(1, "국적별", {"0": "계", "1": "중국"})]
    assert "발급" not in _named(visa, {1: "1"}, "사증발급인정서 발급 현황", "명")


def test_nation_name_from_parsed_indicator_still_gets_owner() -> None:
    """질문 해석이 '베트남 혼인 건수'처럼 나라 이름이 든 지표 이름을 넘겨도 그 이름을 그대로 쓰지
    않고 '국적'과 주인을 붙인다. '국적'과 주인까지 든 이름이면 그대로 쓴다"""
    wife = [
        d.Dim(0, "항목", {"T01": "혼인"}),
        d.Dim(1, "외국인 아내의 국적별", {"0000": "계", "1151": "베트남"}),
    ]
    tbl = "한국인 남편의 혼인종류/외국인 아내의 국적별 혼인"
    plan = d.Plan(pick={1: "1151"}, matched={1: "1151"})
    named = [wife[1]]
    for parsed in ({"indicator": "베트남 혼인 건수"}, {"term": "베트남 혼인 건수"}):
        name = d._plain_name(parsed, named, wife, plan, True, False, "건", "", False, tbl)[0]
        assert name == "베트남 국적 외국인 아내 혼인 건수", parsed
    full = {"indicator": "베트남 국적 외국인 아내 혼인 건수"}
    name = d._plain_name(full, named, wife, plan, True, False, "건", "", False, tbl)[0]
    assert name == "베트남 국적 외국인 아내 혼인 건수"


def test_numbers_are_not_split_to_match_a_cell() -> None:
    """'2024년'을 '20∼24년' 칸('20' · '4년')으로, '2023년'의 끝을 '3년' 칸으로 읽지 않는다"""
    cohabit = d.Dim(2, "동거기간별", {"00": "계", "10": "0∼4년", "60": "20∼24년"})
    assert d._word_hits("2024년 혼인 지속기간 5년 미만 이혼 건수", cohabit) == []
    years = d.Dim(2, "동거기간별", {"00": "계", "03": "3년", "50": "20년 이상"})
    assert d._text_hits("2023년 황혼이혼 건수", [years], set()) == {}
    assert d._text_hits("동거 3년 이혼 건수", [years], set()) == {2: ["03"]}
    # 연도 뒤에 띄어 쓴 수로 시작하는 칸도 찾는다 ('2024 1인 가구')
    one = d.Dim(1, "가구원수별", {"0": "계", "1": "1인가구"})
    assert d._text_hits("2024 1인 가구 수", [one], set()) == {1: ["1"]}
    ages = d.Dim(1, "연령별", {"0": "계", "65": "65세이상"})
    assert d._text_hits("서울 2024 65세 이상 인구", [ages], set()) == {1: ["65"]}
    assert d._text_hits("2024165세 이상 인구", [ages], set()) == {}


def divorce_table(fake_table: dict) -> None:
    items = d.Dim(0, "항목", {"T4": "이혼"})
    cohabit = d.Dim(
        2,
        "동거기간별",
        {"00": "계", "10": "0∼4년", "20": "5∼9년", "50": "20년이상", "60": "20∼24년",
         "80": "30년이상"},
    )  # fmt: skip
    fake_table["tables"]["DT_1PL1502"] = ([items, ONE_PERSON[1], cohabit], 1, "시도")
    fake_table["units"]["DT_1PL1502"] = ("건", True)


def test_band_answer_names_the_band_and_lists_every_cell(fake_table: dict) -> None:
    """구간 합은 이름에 구간을, 계산식에 더한 칸을 모두 적는다. 칸 이름과 글자가 같은 구간
    ('20년 이상' → '20년이상')도 구간으로 둔다 (칸 이름만으로는 '20년이상 수'가 된다)"""
    divorce_table(fake_table)
    spec = build("2024년 혼인 지속기간 5년 미만 이혼 건수", indicator="이혼 건수")
    assert spec["sources"][0]["filters"]["c2_id"] == ["10"]
    assert spec["name"] == "동거기간 5년 미만 이혼 건수"
    assert "동거기간별 0∼4년 (5년 미만)" in spec["formula"]
    spec = build("2023년 동거기간 20년 이상 이혼 건수", indicator="이혼 건수")
    assert spec["name"] == "동거기간 20년 이상 이혼 건수"
    weight_table(fake_table)
    fake_table["tables"]["DT_1PL1502"][0][-1].codes["4"] = "3.5㎏이상"
    fake_table["units"]["DT_1PL1502"] = ("명", True)
    spec = build("2024년 3kg 이상 출생아 수", indicator="출생아 수")
    assert spec["name"] == "출생시 체중 3kg 이상 출생아 수"
    assert "출생시 체중별 3.0 - 3.4㎏ + 3.5㎏이상 (3kg 이상)" in spec["formula"]


@pytest.mark.parametrize(
    ("question", "classes", "cells"),
    [
        ("2024년 3kg 이상 출생아 수", ["체중"], "3kg 이상"),
        # 표는 그 축을 '동거기간별'로 부른다: 분류 이름 바로 뒤의 구간이 그 축을 좁혔다
        ("2024년 혼인 지속기간 5년 미만 이혼 건수", ["혼인 지속기간"], "5년 미만"),
    ],
)
def test_class_narrowed_by_a_band_is_not_a_split_view(
    fake_table: dict, question: str, classes: list, cells: str
) -> None:
    """질문 이해가 구간을 말한 분류('체중')를 나눠 볼 분류로 읽어도, 구간이 그 분류를 좁혔으니
    '나눠 보기'로 거절하지 않고 구간의 칸을 더한다"""
    if "kg" in question:
        weight_table(fake_table)
        fake_table["tables"]["DT_1PL1502"][0][-1].codes["4"] = "3.5㎏이상"
        fake_table["units"]["DT_1PL1502"] = ("명", True)
        over = {"indicator": "출생아 수"}
    else:
        divorce_table(fake_table)
        # 실제 표(DT_1B85008)처럼 항목 칸이 질문의 말과 맞지 않는다: 항목 칸으로는 좁히지 못한다
        dims, region_dim, level = fake_table["tables"]["DT_1PL1502"]
        items = d.Dim(0, "항목", {"T0": "계", "T1": "남편", "T2": "아내"})
        fake_table["tables"]["DT_1PL1502"] = ([items, *dims[1:]], region_dim, level)
        over = {"indicator": "이혼 건수"}
    slots = {"conditions": {"classes": classes}}
    spec, why = d.build("DT_1PL1502", question, {**BASE, **over}, slots=slots)
    assert spec is not None, why
    assert f"({cells})" in spec["formula"]
    assert not spec.get("parts_op") or spec["parts_op"]["op"] != "compare"


def test_numeric_range_needs_an_axis_in_its_unit(fake_table: dict) -> None:
    """'3kg 이상'을 kg 축이 없는 표(출생아수 · 합계출산율)에서 계산하면 조건을 버린 전체 출생아
    수가 된다: 정의어처럼 그 표로는 내지 않는다"""
    items = d.Dim(0, "항목", {"T1": "출생아수(명)", "T2": "합계출산율"})
    fake_table["tables"]["DT_1PL1502"] = ([items, ONE_PERSON[1]], 1, "시도")
    fake_table["units"]["DT_1PL1502"] = ("명", True)
    spec, why = d.build(
        "DT_1PL1502", "2024년 3kg 이상 출생아 수", {**BASE, "indicator": "출생아 수"}
    )
    assert spec is None and why == "질문의 '3kg 이상'을 이 표의 칸으로 만들 수 없음"
    spec, why = d.build(
        "DT_1PL1502", "2024년 3kg 이상 출생아 수", {**BASE, "indicator": "출생아 수"}, {0: "T1"}
    )
    assert spec is None, "칸을 정해 줘도(칸 고르기 LLM) 조건을 버린 값은 내지 않는다"


def test_definition_word_needs_its_cells(fake_table: dict, monkeypatch) -> None:
    """정의어('고령산모' = 모의 연령 35세 이상)를 칸으로 만들지 못하는 표는 조건을 버린 전체 값을
    내지 않는다. 항목 축에 연령 칸이 있는 표는 표 이름의 축 이름으로 잇는다"""
    items = d.Dim(0, "항목", {"T1": "출생아수(명)"})
    fake_table["tables"]["DT_1PL1502"] = ([items, ONE_PERSON[1]], 1, "시도")
    fake_table["units"]["DT_1PL1502"] = ("명", True)
    spec, why = d.build(
        "DT_1PL1502", "2024년 고령산모 출생아 수", {**BASE, "indicator": "출생아 수"}
    )
    assert spec is None and "'고령산모'" in why
    ages = {"T1": "출생아수(명)", "T5": "30-34세(명)", "T6": "35-39세(명)", "T7": "40-44세(명)"}
    fake_table["tables"]["DT_1PL1502"] = ([d.Dim(0, "항목", ages), ONE_PERSON[1]], 1, "시도")
    title = "시군구/ 모의 평균 출산연령, 모의 연령별(5세간격) 출생"
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: {"tbl_nm": title})
    # 맨 위 칸이 닫혀 있으면('40-44세') 35세 이상을 다 덮지 못해 그 표로 내지 않는다
    spec, why = d.build(
        "DT_1PL1502", "2024년 고령산모 출생아 수", {**BASE, "indicator": "출생아 수"}
    )
    assert spec is None and "'고령산모'" in why
    ages["T8"] = "45세이상(명)"
    fake_table["tables"]["DT_1PL1502"] = ([d.Dim(0, "항목", ages), ONE_PERSON[1]], 1, "시도")
    spec = build("2024년 고령산모 출생아 수", indicator="출생아 수")
    assert spec["name"] == "고령산모(35세 이상) 출생아 수"
    assert "항목 35-39세(명) + 40-44세(명) + 45세이상(명)" in spec["formula"]
    # 항목 축 구간은 칸 모두를 더한다 (첫 칸 하나만 세지 않는다)
    assert spec["sources"][0]["item_id"] == ["T6", "T7", "T8"]
    # 비율의 분모는 물은 측정과 이름이 같은 항목 칸 ('출생아수(명)')
    ratio = build("2024년 고령산모 출생아 비율", indicator="출생아 수")
    assert ratio["kind"] == "ratio" and "÷ 출생아수(명)" in ratio["formula"]


def test_defined_word_already_in_the_name_gets_its_range_in_place() -> None:
    """이름에 정의어가 이미 있으면 그 자리에 범위를 붙인다 (앞에 한 번 더 붙이지 않는다)"""
    plan = d.Plan(pick={}, matched={})
    plan.bands = {1: (("A",), "저체중아(2.5kg 미만)")}
    dims = [d.Dim(0, "항목", {"T1": "출생아수"}), d.Dim(1, "체중별", {"A": "2.5kg 미만"})]
    assert d._with_bands("저체중아 출생아 수", plan, dims) == "저체중아(2.5kg 미만) 출생아 수"
    assert d._with_bands("출생아 수", plan, dims) == "저체중아(2.5kg 미만) 출생아 수"


def test_ratio_whole_is_the_one_item_holding_the_band(fake_table: dict, monkeypatch) -> None:
    """물은 측정의 이름이 항목 칸 이름과 달라도('고령산모 비율') 구간 칸을 모두 품는 칸이 하나뿐이면
    그 칸이 분모다 (값으로 확인). 구간 칸을 품지 못하는 칸('평균 출산연령')은 분모가 아니다"""
    items = {"T1": "출생아수(명)", "T5": "30-34세(명)", "T6": "35-39세(명)",
             "T7": "40-44세(명)", "T8": "45세이상(명)", "T9": "모의 평균 출산연령(세)"}  # fmt: skip
    fake_table["tables"]["DT_1PL1502"] = ([d.Dim(0, "항목", items), ONE_PERSON[1]], 1, "시도")
    title = "시군구/ 모의 평균 출산연령, 모의 연령별(5세간격) 출생"
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: {"tbl_nm": title})
    monkeypatch.setattr(
        d,
        "_part_rows",
        lambda tbl, col, num, den, fixed, item: [(100.0, 200.0 if den == "T1" else 33.0)],
    )
    ratio = build("2024년 고령산모 비율", indicator="고령산모 비율")
    assert ratio["kind"] == "ratio" and "÷ 출생아수(명)" in ratio["formula"]


def test_a_table_that_can_build_the_asked_band_is_worth_trying(fake_table: dict) -> None:
    """고른 표가 아닌 후보라도 질문의 구간 · 정의어를 칸으로 만들 수 있으면 시도할 표다
    ('황혼이혼 건수' → 동거기간 칸이 있는 표). 그 칸이 없는 표는 아니다"""
    divorce_table(fake_table)
    assert d._band_on_table("DT_1PL1502", "황혼이혼 건수")
    assert d._band_on_table("DT_1PL1502", "동거기간 20년 이상 이혼 건수")
    fake_table["tables"]["DT_1PL1502"] = (
        [d.Dim(0, "항목", {"T4": "이혼"}), ONE_PERSON[1]],
        1,
        "시도",
    )
    assert not d._band_on_table("DT_1PL1502", "황혼이혼 건수")


def test_question_band_beats_its_own_boundary_cell(fake_table: dict, monkeypatch) -> None:
    """'37주 미만'의 '37주'가 칸 이름과 맞아도 그 칸은 구간 밖이다: 구간의 칸(~23주 … 36주)을
    더한다. '~23주'(23주까지)도 구간 칸으로 읽는다. 항목 축의 이름은 표 이름에서 ('임신기간')"""
    weeks = {
        "T0": "총계",
        "T1": "~23주",
        "T2": "24~27주",
        "T3": "32~35주",
        "T4": "36주",
        "T5": "37주",
    }
    fake_table["tables"]["DT_1PL1502"] = ([d.Dim(0, "항목", weeks), ONE_PERSON[1]], 1, "시도")
    fake_table["units"]["DT_1PL1502"] = ("명", True)
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: {"tbl_nm": "시도/임신기간별 출생"})
    spec = build("2024년 임신 37주 미만 출생아 수", indicator="출생아 수")
    assert spec["sources"][0]["item_id"] == ["T1", "T2", "T3", "T4"]
    assert spec["name"] == "임신기간 37주 미만 출생아 수"
    # 물은 구간 안의 칸 하나와 맞으면 전처럼 그 칸 ('37주' 칸 = 37주 출생)
    assert (
        build("2024년 임신 37주 출생아 수", indicator="출생아 수")["sources"][0]["item_id"] == "T5"
    )


def test_scope_notice_keeps_only_what_was_not_answered() -> None:
    """계획이 지표를 모두 범위 밖으로 봤는데 표로 계산하면 '답하지 못했다'고 적지 않는다"""
    h = {
        "combine": {"out_of_scope": ["저체중아 비율"]},
        "plan": {"indicators": [{"span": "저체중아 비율", "scope": "out"}]},
    }
    assert d.answered_scope(h)["out_of_scope"] == []
    h["plan"]["indicators"].append({"span": "출생아 수", "scope": "in"})
    assert d.answered_scope(h)["out_of_scope"] == ["저체중아 비율"]


def test_unit_from_item_name_when_no_unit_is_loaded(fake_table: dict, monkeypatch) -> None:
    items = d.Dim(0, "항목", {"T6": "35-39세(명)", "T0": "모의 평균 출산 연령(세)"})
    fake_table["tables"]["DT_1PL1502"] = ([items], None, "전국")
    monkeypatch.setattr(lookup, "_in", lambda col, tbl_id, n, codes: ("true", []))
    monkeypatch.setattr(lookup, "_tbl_key", lambda tbl_id: 1)
    monkeypatch.setattr(d, "_rows", lambda sql, params: [{"whole": True}])
    assert d._item_unit("DT_1PL1502", "T6") == ("명", True)
    assert d._item_unit("DT_1PL1502", "T0") is None  # '세'는 세는 단위가 아니다


def test_population_ratio_keeps_the_denominator_name_for_age_cells() -> None:
    """모집단을 연령으로 좁힌 비율: 분모가 연령 칸 목록이어도 모집단 이름이 분모 이름이다"""
    whole = {"T1": "총인구", "65": "65-69세"}
    assert d._whole_name("65세 이상", whole, ["65", "70", "75"]) == "65세 이상"
    assert d._whole_name(None, whole, ["65", "70"]) == ""
    assert d._whole_name(None, whole, "T1") == "총인구"
    assert d._whole_name("65세 이상", whole, "T1") == "65세 이상"


def test_sex_pair_on_the_item_axis_uses_the_group_total_not_a_sum() -> None:
    """(12/01) 항목 축이 '○○_계 · ○○_남자 · ○○_여자'인 표: 남 · 여 두 칸은 더할 갈래가 아니라
    성별로 나뉜 한 대상이다. 합으로 만들지 않고 묶음의 계 칸을 쓴다 (연령 조건이 실린다)"""
    items = d.Dim(0, "항목", {"T1": "등록 인구_계", "T2": "등록 인구_남자", "T3": "등록 인구_여자"})
    ages = d.Dim(2, "연령별", {"000": "합계", "A1": "0~4세", "A2": "5~9세", "A3": "10~14세"})
    assert d._sex_group_total(items) == "T1"
    assert (
        d._category_sum("등록 인구 몇 명", [items, ages], set(), "연령 및 성별 등록 인구") is None
    )
    plain = d.Dim(3, "성별", {"0": "계", "1": "남자", "2": "여자"})
    assert d._sex_group_total(plain) is None  # 이름이 묶음 꼴이 아니면 해당 없음


def test_all_members_of_a_group_read_the_group_total() -> None:
    """(12/01) 한 묶음의 갈래 칸 전부는 더하지 않고 묶음의 계 칸을 읽는다. 묶음이 여럿인 축이나
    갈래 일부만 고른 경우는 해당 없음"""
    one = d.Dim(0, "항목", {"T1": "등록 인구_계", "T2": "등록 인구_갑", "T3": "등록 인구_을"})
    assert d._group_total(one, ["T2", "T3"]) == "T1"
    assert d._group_total(one, ["T2"]) is None
    assert d._named_subtotal(one, "등록 인구 추이") == "T1"
    assert d._named_subtotal(one, "전입 인구 추이") == "T1"  # '인구'가 묶음 이름의 낱말
    assert d._named_subtotal(one, "가구 수 추이") is None
    two = d.Dim(
        0,
        "항목",
        {"A0": "가_계", "A1": "가_갑", "A2": "가_을", "B0": "나_계", "B1": "나_갑", "B2": "나_을"},
    )
    assert d._named_subtotal(two, "가 추이") is None  # 묶음이 여럿이면 칸 고르기가 정한다
    assert d._group_total(two, ["A1", "A2"]) == "A0"
    assert d._group_total(two, ["A1", "B1"]) is None


def test_binding_that_only_names_the_counted_unit_is_not_an_answer() -> None:
    """(12/01) 잇기가 표가 세는 대상의 합계 칸('가구-계')만 이었으면 조건을 이은 것이 아니다:
    그 칸으로 답하지 않고 칸 고르기로 넘긴다. 다른 칸을 이었으면 그대로 쓴다"""
    from app.services.table_binding.binding import Binding, Bound

    name = "가구원수별/동물 보유 유형별가구-시도"
    unit = Bound("word", "가구-계", "value", 0, ["T00"], ["가구-계"])
    total = Bound("가구원수", "계", "total", 2, ["000"], ["계"])
    cell = Bound("word", "보유가구-계", "value", 0, ["T20"], ["보유가구-계"])
    assert d.only_counted_unit(Binding("T", bound=[unit, total]), name)
    assert not d.only_counted_unit(Binding("T", bound=[cell, total]), name)
    assert not d.only_counted_unit(Binding("T", bound=[total]), name)  # 이은 말이 없으면 해당 없음


@pytest.mark.parametrize(
    ("question", "unit", "dropped"),
    [
        # 비중(%)만 물었는데 다른 표의 가구 수로 답했다
        ("가구원 모두 65세 이상인 가구가 전체 가구에서 몇 % 차지해?", "가구", True),
        ("서울 1인 가구 비율은?", "%", False),
        ("서울 1인 가구 비율이랑 가구 수는 몇 가구야?", "가구", False),  # 수도 물음
        ("서울 1인 가구는 몇 가구야?", "가구", False),
    ],
)
def test_share_question_answered_as_count_is_dropped(question, unit, dropped) -> None:
    res = {"status": "ok", "result": {"unit": unit, "value": 1}}
    assert d._share_answered_as_count(question, res) is dropped


# ---- 칸 여럿으로 계산: 두 칸의 차이 · 몇 배, 여러 분류에 걸친 비율, 수 범위의 합 ----

DAY_NIGHT = [
    d.Dim(
        0,
        "항목",
        {
            "T00": "상주인구",
            "T11": "유입 인구-통근",
            "T12": "유입 인구-통학",
            "T21": "유출 인구-통근",
            "T30": "주간 인구",
            "T40": "주간 인구 지수",
        },
    ),
    d.Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"}),
]
DAY_NIGHT_TABLE = "성, 연령별 상주(야간)/주간 인구-시군구"


def test_measure_word_is_not_a_cell_group_to_add() -> None:
    """'낮 인구가 밤 인구의 몇 배'의 '인구'는 '…인구' 칸들을 더하라는 말이 아니다:
    더하지 않고 칸을 정하지 못한 것으로 두어 칸 고르기 LLM 에 넘긴다"""
    q = "2010년 서울 중구 낮 인구가 밤 인구의 몇 배였어?"
    assert d._category_sum(q, DAY_NIGHT, {1}, DAY_NIGHT_TABLE) is None
    plan, why = d.choose(q, {"sex": "계"}, DAY_NIGHT, 1, tbl_nm=DAY_NIGHT_TABLE)
    assert plan is None and why == "질문의 말과 맞는 칸이 없음"


LIFE = [
    d.Dim(0, "항목", {"T1": "인구동태건수 및 동태율 추이"}),
    d.Dim(
        1,
        "기본항목별",
        {
            "12": "사망자수(명)",
            "22": "조사망률(천명당)",
            "61": "기대수명(출생시 기대여명)",
            "62": "기대수명(출생시 기대여명) - 남",
            "63": "기대수명(출생시 기대여명) - 여",
        },
    ),
]


@pytest.fixture
def life(fake_table: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_table["tables"]["LIFE"] = (LIFE, None, "전국")
    fake_table["units"]["LIFE"] = ("", False)
    monkeypatch.setattr(lookup, "_table", lambda t: {"tbl_nm": "사망자수, 조사망률, 기대수명"})


def test_sex_split_cells_are_one_value_not_a_sum() -> None:
    assert d._sex_split(LIFE[1], ["61", "62", "63"]) == ("61", {"남": "62", "여": "63"})
    assert d._sex_split(LIFE[1], ["12", "62", "63"]) is None  # 앞말이 다른 칸
    q = "기대수명 여자가 남자보다 몇 년 길어?"
    assert d._category_sum(q, LIFE, set(), "사망자수, 조사망률, 기대수명") is None


@pytest.mark.usefixtures("life")
def test_sex_split_value_compares_its_male_and_female_cells() -> None:
    q = "기대수명 여자가 남자보다 몇 년 길어?"
    spec, why = d.build("LIFE", q, {**BASE, "regions": [], "year": None})
    assert why is None
    op = spec["parts_op"]
    assert (op["op"], op["codes"], op["labels"]) == ("compare", ["62", "63"], ["남자", "여자"])
    assert spec["name"] == "기대수명(출생시 기대여명)"


@pytest.mark.usefixtures("life")
@pytest.mark.parametrize(
    ("question", "sex", "cell"), [("여자 기대수명", "여", "63"), ("기대수명", "계", "61")]
)
def test_sex_split_value_reads_the_asked_sex_or_the_whole(question, sex, cell) -> None:
    spec, why = d.build("LIFE", question, {**BASE, "regions": [], "sex": sex})
    assert why is None and spec["sources"][0]["filters"]["c1_id"] == cell


def test_both_sexes_compared_by_words_when_cells_are_husband_and_wife() -> None:
    items = d.Dim(0, "항목", {"T1": "남편", "T2": "아내"})
    region = d.Dim(1, "시도별", {"00": "전국"})
    q = "재혼할 때 남자와 여자 평균 연령 차이 몇 살이야?"
    plan, why = d.choose(q, {"sex": "계"}, [items, region], 1)
    assert why is None and plan.multi == (0, ["T1", "T2"], "compare")
    # 부부 단위 건수 표의 남편 · 아내 칸은 같은 혼인을 한 번씩 센 것이라 견주지 않는다
    plan, _ = d.choose(q, {"sex": "계"}, [items, region], 1, couple=True)
    assert plan is None or plan.multi is None
    # 지역 둘을 견주는 질문의 '남녀'는 견줄 대상이 아니다
    two = {"sex": "계", "regions": ["서울", "부산"]}
    plan, _ = d.choose("서울과 부산의 남녀 차이", two, [items, region], 1)
    assert plan is None or plan.multi is None


def test_average_asked_but_cells_are_counts(fake_table: dict, monkeypatch) -> None:
    items = d.Dim(0, "항목", {"T1": "남편", "T2": "아내"})
    region = d.Dim(1, "시도별", {"00": "전국"})
    fake_table["tables"]["REMARRY"] = ([items, region], 1, "시도")
    fake_table["units"]["REMARRY"] = ("건", True)
    monkeypatch.setattr(lookup, "_table", lambda t: {"tbl_nm": "시도/사별후 재혼연령별 혼인"})
    q = "재혼할 때 남자와 여자 평균 연령 차이 몇 살이야?"
    spec, why = d.build("REMARRY", q, {**BASE, "regions": []})
    assert spec is None and why == "평균을 물었는데 이 통계표의 칸은 건수"
    assert d.AVERAGE_ASK.search("전국 평균보다 많은 시도") is None


MARRIAGE_KIND = {"00": "총계", "10": "초혼", "20": "재혼", "99": "미상"}
COUPLE_KINDS = [
    d.Dim(0, "항목", {"T3": "혼인"}),
    d.Dim(1, "시도별", {"00": "전국", "11": "서울특별시"}),
    d.Dim(2, "남편의 혼인종류별", MARRIAGE_KIND),
    d.Dim(3, "아내의 혼인종류별", MARRIAGE_KIND),
]


@pytest.fixture
def couple_kinds(fake_table: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_table["tables"]["KINDS"] = (COUPLE_KINDS, 1, "시도")
    fake_table["units"]["KINDS"] = ("건", True)
    monkeypatch.setattr(lookup, "_table", lambda t: {"tbl_nm": "시도/부부의 혼인종류별 혼인"})


@pytest.mark.usefixtures("couple_kinds")
def test_ratio_over_cells_of_two_classifications() -> None:
    """'혼인 중 남녀 모두 초혼인 비율' = (남편 초혼 · 아내 초혼) ÷ (남편 총계 · 아내 총계)"""
    q = "작년 혼인 중에 남녀 모두 초혼인 비율 몇 %야?"
    spec, why = d.build("KINDS", q, {**BASE, "regions": [], "year": 2025})
    assert why is None and spec["kind"] == "ratio"
    src = spec["sources"][0]
    assert src["filters"] == {"c2_id": "10", "c3_id": "10"}
    assert (src["den_item_id"], src["den_filters"]) == ("T3", {"c2_id": "00", "c3_id": "00"})
    assert spec["formula"] == "남편 초혼 · 아내 초혼 ÷ 혼인 전체 × 100"


@pytest.mark.usefixtures("couple_kinds")
def test_ratio_over_two_classifications_refuses_a_cell_in_the_population() -> None:
    q = "작년 초혼 남편 중에 아내도 초혼인 비율은?"
    spec, why = d.build("KINDS", q, {**BASE, "regions": [], "year": 2025})
    assert spec is None and why == "비율의 분자·분모를 정하지 못함"


@pytest.mark.usefixtures("commute")
def test_parts_answer_steps_back_to_the_year_every_cell_has(monkeypatch) -> None:
    def value(spec, region, year, sex="계", ages=None):
        code = spec["sources"][0]["item_id"]
        v = None if year == 2020 and code == "B" else VALUES[code]
        base = {"status": "ok", "unit": "명", "region": "전국", "source": "출처", "basis": "기준"}
        return {**base, "value": v, "tbl_id": "DT_1PL1502", "url": "u"}

    monkeypatch.setattr(lookup, "value", value)
    q = "걸어서 통근한 사람과 자전거로 한 사람 차이는?"
    p = {**BASE, "regions": [], "year": None}
    spec, why = d.build("DT_1PL1502", q, p)
    assert why is None
    res = d.parts_answer(p, spec, q)
    assert res["answer"].startswith("2019년 전국의 ")
    assert "걸어서가 자전거보다 6명 많습니다" in res["answer"].split("\n")[0]
    assert "2020년 값이 아직 없는 칸이 있어 2019년 값으로 계산했습니다" in res["answer"]
    asked = d.parts_answer({**p, "year": 2020}, spec, q)  # 연도를 말했으면 그 해 그대로
    assert asked["result"]["year"] == 2020


KIDS = [
    d.Dim(
        0,
        "항목",
        {
            "T01": "기혼여성(15세 이상)-계",
            "T02": "출생자녀 0명",
            "T03": "출생자녀 1명",
            "T04": "출생자녀 2명",
            "T05": "출생자녀 3명",
            "T06": "출생자녀 4명",
            "T07": "출생자녀 5명이상",
        },
    ),
    d.Dim(1, "행정구역별", {"00": "전국"}),
    d.Dim(2, "사망자녀수별", {"0": "계", "1": "0명", "2": "1명", "3": "2명", "4": "3명 이상"}),
]


def test_child_count_range_is_the_sum_of_the_cells_covering_it(fake_table, monkeypatch) -> None:
    fake_table["tables"]["KIDS"] = (KIDS, 1, "시도")
    fake_table["units"]["KIDS"] = ("명", True)
    monkeypatch.setattr(
        lookup,
        "_table",
        lambda t: {"tbl_nm": "사망자녀 수 및 출생자녀수별 기혼여성인구(15세 이상)-시도"},
    )
    q = "2010년 결혼한 여자 중에 아이를 세 명 이상 낳은 사람 모두 몇 명이었어?"
    parsed = {**BASE, "regions": [], "year": 2010, "sex": "여", "grounded": False}
    spec, why = d.build("KIDS", q, {**parsed, "indicator": "셋째 이상 출생아 수"})
    assert why is None
    src = spec["sources"][0]
    assert src["item_id"] == ["T05", "T06", "T07"]
    # '낳은' 자녀 수를 물었다: 사망자녀 수 '3명 이상' 칸은 조건이 아니다
    assert src["filters"] == {"c2_id": "0"}
    assert spec["name"].startswith("출생자녀수 3명 이상") and "셋째" not in spec["name"]
    assert d._count_tiles(KIDS[0], (2, 3), d._cell_child_counts) == ["T04", "T05"]
    assert d._count_tiles(KIDS[0], (4, 4), d._cell_child_counts) == []  # 칸 하나는 범위 합이 아니다


ORDER = [
    d.Dim(0, "항목", {"T1": "계"}),
    d.Dim(1, "시도별", {"00": "계"}),
    d.Dim(
        3,
        "출산순위별",
        {"00": "총계", "01": "1아", "02": "2아", "03": "3아", "04": "4아이상", "99": "미상"},
    ),
]


def test_birth_order_range_is_the_sum_of_order_cells(fake_table, monkeypatch) -> None:
    fake_table["tables"]["ORDER"] = (ORDER, 1, "시도")
    fake_table["units"]["ORDER"] = ("명", True)
    monkeypatch.setattr(lookup, "_table", lambda t: {"tbl_nm": "시도/출산순위별 출생"})
    q = "작년에 첫째 말고 둘째부터 태어난 아기 다 합치면 몇 명이야?"
    slots = {"conditions": {"items": ["둘째 이상"], "classes": []}}
    spec, why = d.build("ORDER", q, {**BASE, "regions": [], "year": 2025}, None, slots)
    assert why is None
    assert spec["sources"][0]["filters"]["c3_id"] == ["02", "03", "04"]
    assert "둘째 이상" in spec["cells"]
    # 쌍태아 이상만 센 표는 질문한 대상(모든 출생)이 아니다
    monkeypatch.setattr(lookup, "_table", lambda t: {"tbl_nm": "시도/출산순위별 출생(쌍태아 이상)"})
    spec, why = d.build("ORDER", q, {**BASE, "regions": [], "year": 2025}, None, slots)
    assert spec is None and why == "질문에 없는 '쌍태아' 대상으로 좁힌 통계표"


@pytest.mark.parametrize(
    ("question", "title", "subset"),
    [
        ("둘째 이상 출생아 수", "시도/출산순위별 출생(쌍태아 이상)", "쌍태아"),
        ("쌍둥이 출생아 수", "시도/출산순위별 출생(쌍태아 이상)", None),
        ("서울 기혼자 수", "시도/초혼연령/성별 기혼자", None),  # 분류 이름의 말은 대상이 아니다
        ("결혼한 사람 평균 나이", "시도별 평균재혼연령", "재혼"),
    ],
)
def test_unasked_subset_of_the_table(question, title, subset) -> None:
    assert d._unasked_subset(question, title) == subset


def test_cell_llm_cells_used_together_are_compared(cell_llm, fake_table, monkeypatch) -> None:
    """칸 고르기 LLM 이 한 분류의 칸 둘을 함께 골랐다 ('낮 인구' · '밤 인구' → 주간 · 상주 인구):
    견주는 질문이면 두 칸을 견주고, 칸 하나(forced)로는 다시 만들 수 없어 캐시에 남기지 않는다"""
    fake_table["tables"]["DT_1PL1502"] = fake_table["tables"]["A"] = (DAY_NIGHT, 1, "시군구")
    fake_table["units"]["DT_1PL1502"] = ("명", True)
    monkeypatch.setattr(lookup, "_table", lambda t: {"tbl_nm": DAY_NIGHT_TABLE})
    monkeypatch.setattr(lookup, "_years", lambda src: (2010, 2010))
    values = {"T30": 405978.0, "T00": 116631.0}

    def value(spec, region, year, sex="계", ages=None):
        code = spec["sources"][0]["item_id"]
        base = {"status": "ok", "unit": "명", "region": "서울특별시 중구", "source": "출처"}
        return {**base, "basis": "기준", "value": values.get(code), "tbl_id": "A", "url": "u"}

    monkeypatch.setattr(lookup, "value", value)

    async def build_or_fail(
        tbl_id, org_id, question, parsed, step, forced=None, slots=None, fetch_sem=None
    ):
        if not (slots or {}).get("binding_multi"):
            return None, "질문의 말과 맞는 칸이 없음"
        return d.build("DT_1PL1502", question, parsed, forced, slots)

    monkeypatch.setattr(d, "_build", build_or_fail)
    cell_llm["reply"] = {
        "fits": "예",
        "reason": "r",
        "read_as": [{"질문": "낮 인구", "표": "주간 인구"}],
        "together": {"분류": "항목", "칸": ["5", "1"]},
        "picks": {"항목": "정할 수 없음"},
    }
    cands = [_cand("A", 1, picked=True, checks={"year": True}, review={"match": "exact"})]
    trace: dict = {}
    q = "2010년 서울 중구 낮 인구가 밤 인구의 몇 배였어?"
    p = {**BASE, "regions": ["서울 중구"], "year": 2010}
    res = asyncio.run(d.compute_from_handoff(q, p, _found(cands), trace))
    assert res is not None
    assert res["status"] == "ok"
    assert res["result"]["parts_op"]["op"] == "compare"
    assert res["result"]["parts_op"]["times"] == 3.48
    assert trace["dynamic"][-1]["by"] == d.TOGETHER_BY
    assert cell_llm["remembered"] == []
    # 견주거나 더하는 말이 없으면 칸 여럿으로 계산하지 않는다
    q = "2010년 서울 중구 낮 인구와 밤 인구"
    assert asyncio.run(d.compute_from_handoff(q, p, _found(cands), {})) is None


FARM = [
    d.Dim(0, "항목", {"T01": "농림어업종사자", "T02": "외국인 아내"}),
    d.Dim(1, "시도별", {"00": "전국", "11": "서울특별시"}),
]
FARM_TABLE = "농림어업종사자와 외국인 아내와의 혼인"


def test_or_word_sums_only_the_cells_it_links() -> None:
    """'또는 · (이)나 · -거나'는 그 말 앞 낱말이 고른 칸일 때만 칸들을 더하라는 말이다"""
    q = "농사짓거나 어업 하는 남자가 외국 여자랑 결혼한 거"
    assert not d._or_links(q, FARM[0], ["T01", "T02"])
    modes = d.Dim(0, "항목", MODES)
    assert d._or_links("걸어서 가거나 자전거 타는 사람", modes, ["W", "B"])
    assert d._or_links("걸어서나 자전거로 통근한 사람", modes, ["W", "B"])
    pets = d.Dim(0, "항목", {"1": "단일-개", "2": "단일-고양이"})
    assert d._or_links("강아지나 고양이 키우는 집", pets, ["1", "2"])


@pytest.mark.parametrize(("rows", "ok"), [([(1.0, 2.0), (3.0, 3.0)], True), ([(5.0, 2.0)], False)])
def test_table_subject_and_a_cell_inside_it_reads_the_cell(
    fake_table, monkeypatch, rows, ok
) -> None:
    """'농림어업종사자와 외국인 아내와의 혼인' 표에서 '농사 · 어업 하는 남자가 외국 여자랑
    결혼한 건수': 대상 칸(농림어업종사자)은 표 주제고 질문은 그 안의 '외국인 아내' 칸이다.
    그 칸이 대상 칸 이하인지 자료로 확인하고, 아니면 고르지 않는다"""
    fake_table["tables"]["FARM"] = (FARM, 1, "시도")
    fake_table["units"]["FARM"] = ("건", True)
    fake_table["rows"]["rows"] = rows
    monkeypatch.setattr(lookup, "_table", lambda t: {"tbl_nm": FARM_TABLE})
    q = "농사짓거나 어업 하는 남자가 외국 여자랑 결혼한 거 지난해 몇 건이야?"
    spec, why = d.build("FARM", q, {**BASE, "regions": [], "year": 2025})
    if ok:
        assert why is None and spec["sources"][0]["item_id"] == "T02"
        assert "정하지 못해" not in spec["note"]
    else:
        assert spec is None and why == "항목에서 칸을 고르지 못함"


MIGRANTS = [
    d.Dim(0, "항목", {"16110AAA2": "이주자 현황"}),
    d.Dim(1, "행정구역(시군구)별", {"00": "합계", "38": "경상남도"}),
    d.Dim(3, "성별", {"0": "계", "1": "남자", "2": "여자", "3": "자녀"}),
]


@pytest.mark.parametrize(
    ("rows", "codes"),
    [
        # 계 = 남 + 여 + 자녀: 계가 이미 자녀를 담았다 → 계를 이루는 칸들의 합으로 보인다
        ({"apart": [(3873.0, 5111.0)], "inside": [(5111.0, 5111.0)]}, ["1", "2", "3"]),
        # 계 = 남 + 여: 자녀는 계 밖이다 → 계 + 자녀
        ({"apart": [(3873.0, 3873.0)], "inside": [(5111.0, 3873.0)]}, ["0", "3"]),
    ],
)
def test_total_plus_a_non_sex_cell_is_decided_by_data(fake_table, monkeypatch, rows, codes) -> None:
    """'이주자에 그 자녀까지 다 합치면': 성별 분류(계 · 남자 · 여자 · 자녀)의 '자녀'를 계와 더할지
    계가 이미 담았는지를 자료로 가린다"""
    fake_table["tables"]["MIG"] = (MIGRANTS, 1, "시군구")
    fake_table["units"]["MIG"] = ("명", True)
    monkeypatch.setattr(
        lookup, "_table", lambda t: {"tbl_nm": "시군구별/성별 국제결혼 이주자 현황(2006)"}
    )

    def part_rows(tbl_id, col, num, den, fixed, item):
        return rows["inside"] if "3" in num else rows["apart"]

    monkeypatch.setattr(d, "_part_rows", part_rows)
    q = "2006년 경상남도 국제결혼 이주자에 그 자녀까지 다 합치면 몇 명이었어?"
    spec, why = d.build("MIG", q, {**BASE, "regions": ["경상남도"], "year": 2006})
    assert why is None
    assert (spec["parts_op"]["op"], spec["parts_op"]["codes"]) == ("sum", codes)


def test_total_plus_a_non_sex_cell_refused_when_data_does_not_tell(fake_table, monkeypatch) -> None:
    fake_table["tables"]["MIG"] = (MIGRANTS, 1, "시군구")
    fake_table["units"]["MIG"] = ("명", True)
    monkeypatch.setattr(
        lookup, "_table", lambda t: {"tbl_nm": "시군구별/성별 국제결혼 이주자 현황(2006)"}
    )
    monkeypatch.setattr(d, "_part_rows", lambda *a: [(1.0, 9.0)])
    q = "2006년 경상남도 국제결혼 이주자에 그 자녀까지 다 합치면 몇 명이었어?"
    spec, why = d.build("MIG", q, {**BASE, "regions": ["경상남도"], "year": 2006})
    assert spec is None and "합계에 들었는지 알 수 없음" in why


def test_rate_cell_of_one_age_band_skips_the_part_within_whole_check(fake_table) -> None:
    """비율 칸(65~69세 사망률)은 전체 연령 비율보다 클 수 있다: 칸 하나면 부분 ≤ 전체를 보지
    않고, 비율 칸 여럿은 더하지 않는다. 건수는 그대로 본다"""
    fake_table["units"]["DT_1PL1502"] = ("십만명당", False)
    fake_table["rows"]["rows"] = [(9.0, 2.0)]
    q = {**BASE, "ages": [[65, 69]]}
    spec, why = d.build("DT_1PL1502", "2020년 서울 65~69세 1인가구", q)
    assert spec is not None, why
    assert spec["unit"] == "10만 명당 명"  # 값은 '10만 명당 9명'으로 쓴다
    spec, why = d.build("DT_1PL1502", "2020년 서울 65~74세 1인가구", {**q, "ages": [[65, 74]]})
    assert spec is None and why == "비율 · 평균 칸은 연령 구간 여럿을 더할 수 없음"
    fake_table["units"]["DT_1PL1502"] = ("가구", True)
    d.CHECKS.clear()
    spec, why = d.build("DT_1PL1502", "2020년 서울 65~69세 1인가구", q)
    assert spec is None and "분자가 분모보다 큰" in why


def test_handoff_drops_generation_word_read_as_age() -> None:
    """통계표 찾기 해석이 '1세대 가구'를 1세로 읽어도 연령 조건으로 넘기지 않는다"""
    q = "태백시에 부부와 기타 친척이 함께 사는 1세대 가구 몇 가구야?"
    out, _ = d.to_parsed(
        {"conditions": {}, "age": {"lo": 1, "hi": 1}}, {"type": "value"}, question=q
    )
    assert out.get("ages") is None
    out, _ = d.to_parsed({"conditions": {}, "age": {"lo": 30, "hi": 39}}, {}, question="30대 인구")
    assert out["ages"] == [[30, 39]]


def test_filled_period_is_not_measured_from_the_placeholder_cell_of_a_ranked_axis() -> None:
    """국적별 순위처럼 한 분류의 칸 여럿을 견줄 때, 그 분류에 자리만 채운 칸으로 기간을 재지
    않는다"""
    src = {"table": "DT_X", "item_id": "T1", "filters": {"c1_id": "A01", "c3_id": "TOT"}}
    ranked = d._period_probes(src, (1, ["A01", "A02"], "rank"))
    assert [p["filters"] for p in ranked] == [{"c1_id": ["A01", "A02"], "c3_id": "TOT"}]
    assert d._period_probes(src, None) == [src]  # 칸 하나 값은 그 칸의 기간으로
    assert d._period_probes(src, (0, ["T1", "T2"], "sum")) == [src]  # 항목 축은 그대로
    # 비교 · 합계는 견주는 칸마다 따로 잰다
    both = d._period_probes(src, (1, ["A01", "A02"], "compare"))
    assert [p["filters"]["c1_id"] for p in both] == ["A01", "A02"]


def test_filled_period_of_compared_cells_ignores_the_cells_not_compared(monkeypatch) -> None:
    """비교 · 합계는 견주는 칸에 모두 값이 있는 해까지다. 견주지 않는 칸에만 최근 값이 있다고
    기간 제한을 풀면, 견주는 칸에 값이 없는 해를 골라 '자료 없음'이 된다.
    순위는 칸마다 값이 있는 만큼 견주므로 견주는 칸들 가운데 가장 늦은 해까지다"""
    from app.services.statistics import lookup

    ends = {"A01": (2015, 2021), "A02": (2016, 2021), "A03": (2015, 2025)}

    def filled(tbl_id, items, filters):
        codes = dict(filters)["c1_id"]
        codes = [codes] if isinstance(codes, str) else list(codes)
        return min(ends[c][0] for c in codes), max(ends[c][1] for c in codes)

    monkeypatch.setattr(d, "_filled_years_db", filled)
    monkeypatch.setattr(lookup, "_years", lambda src: (2015, 2025))
    src = {"table": "DT_X", "item_id": "T1", "filters": {"c1_id": "A01"}}
    # 두 칸 모두 2021년까지: 다른 칸(A03)의 2025년 값에 끌려가지 않는다
    assert d._filled_years(src, (1, ["A01", "A02"], "compare")) == (2016, 2021)
    assert d._filled_years(src, (1, ["A01", "A02"], "sum")) == (2016, 2021)
    # 한 칸이라도 일찍 끝나면 그해까지
    assert d._filled_years(src, (1, ["A01", "A03"], "compare")) == (2015, 2021)
    # 순위: 견주는 칸 가운데 표의 마지막 해까지 값이 있는 칸이 있으면 제한하지 않는다
    assert d._filled_years(src, (1, ["A01", "A03"], "rank")) is None
    assert d._filled_years(src, (1, ["A01", "A02"], "rank")) == (2015, 2021)
    # 분류별 목록도 순위처럼 보이는 칸 가운데 가장 늦은 해까지: 칸마다 공표 시점이 달라도
    # 최신 값이 있는 칸이 있으면 이전 해로 돌아가지 않는다
    assert d._filled_years(src, (1, ["A01", "A03"], "list")) is None
    assert d._filled_years(src, (1, ["A01", "A02"], "list")) == (2015, 2021)
    # 칸 하나 값은 그 칸의 기간
    assert d._filled_years(src) == (2015, 2021)


def test_filled_period_query_keeps_a_list_of_cells_as_a_list(monkeypatch) -> None:
    """칸 여럿의 기간을 한 번에 잴 때 칸 목록이 조건에 목록으로 간다. 캐시 키의 튜플째로 가면
    칸 코드 하나로 읽혀 조건이 'false'가 되고, 기간을 못 재 순위가 값이 없는 해를 고른다"""
    from app.services.statistics import lookup

    seen = {}

    def conds(src, item_key, filters, age_codes):
        seen.update(filters)
        return ["true"], []

    monkeypatch.setattr(lookup, "_conds", conds)
    monkeypatch.setattr(lookup, "_tbl_key", lambda tbl_id: 1)
    monkeypatch.setattr(d, "_rows", lambda sql, params: [{"lo": 2015, "hi": 2021}])
    d._filled_years_db.cache_clear()
    src = {"table": "DT_LIST", "item_id": "T1", "filters": {"c1_id": ["A01", "A02"], "c3_id": "T"}}
    assert d._filled_span(src) == (2015, 2021)
    assert seen == {"c1_id": ["A01", "A02"], "c3_id": "T"}
    d._filled_years_db.cache_clear()


NATURALIZED = [
    d.Dim(0, "항목", {"A5": "한국국적"}),
    d.Dim(1, "행정구역(시군구)별", {"00": "합계", "11": "서울특별시"}),
    d.Dim(2, "국적별", {"T": "합계", "CN": "중국", "VN": "베트남"}),
]


def test_item_that_is_not_a_person_takes_the_table_subject_as_its_name(
    fake_table, monkeypatch
) -> None:
    fake_table["tables"]["NAT"] = (NATURALIZED, 1, "시군구")
    fake_table["units"]["NAT"] = ("명", True)
    title = {"tbl_nm": "이전국적별 한국국적을 취득한 자(계)"}
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: title)
    spec, why = d.build("NAT", "한국국적 취득한 사람 수", {**BASE, "indicator": "", "term": ""})
    assert spec is not None, why
    assert spec["name"] == "한국국적을 취득한 자 수"


@pytest.mark.needs_data
@pytest.mark.parametrize("table_sex", ["여", None])
def test_value_of_a_one_sex_table_is_marked_with_that_sex(monkeypatch, table_sex) -> None:
    spec = {
        "name": "혼인 귀화자 수",
        "kind": "count",
        "note": "",
        "cells": "",
        "fixed": {"sex": "계"},
        "sources": [{"table": "F", "item_id": "A6"}],
    }
    seen = []

    async def build(tbl_id, org_id, question, parsed, *args, **kwargs):
        assert parsed["sex"] is None  # 표에 성별 칸이 없다: 성별을 칸에서 찾으면 값을 못 낸다
        return spec, None

    async def answer(parsed, trace, question):
        seen.append(parsed)
        return {"status": "ok", "answer": "", "parsed": parsed, "result": {"value": 1}}

    monkeypatch.setattr(d, "_build", build)
    monkeypatch.setattr(d, "band_fit", lambda *args: None)
    monkeypatch.setattr(d.qa.service, "answer", answer)
    slots = {"table_sex": table_sex} if table_sex else {}
    parsed = {**BASE, "sex": table_sex, "year": 2015}
    asyncio.run(d._try_once("F", None, "혼인 귀화자", parsed, {"dynamic": []}, {}, slots))
    q = seen[0]
    used = q["dynamic_spec"]
    assert q["sex"] == table_sex
    assert used["fixed"]["sex"] == (table_sex or "계")
    if table_sex:
        assert lookup._sources_for_sex(used, "여") and not lookup._sources_for_sex(used, "남")
    assert "by_sex" not in spec["sources"][0]


@pytest.mark.parametrize(
    ("target", "area"),
    [
        ("서울·인천·경기", "서울·인천·경기"),
        ("제주", "제주"),
        ("전체", None),  # 전국의 다른 이름으로도 찾아진다
        ("유학생", None),
        ("서울·유학생", None),
        (None, None),
    ],
)
def test_table_area_is_only_a_target_made_of_regions(monkeypatch, target, area) -> None:
    kinds = {"서울": "시도", "인천": "시도", "경기": "시도", "제주": "시도", "전체": "전국"}

    def resolve(name):
        kind = kinds.get(name)
        return {"status": "ok", "kind": kind} if kind else {"status": "unknown_region"}

    monkeypatch.setattr(indicators, "resolve_region", resolve)
    assert search.table_area(target) == area


def test_total_row_of_an_area_table_is_not_called_the_whole_country() -> None:
    result = {
        "region": "전국",
        "split": [{"region": "전국", "value": 1}, {"region": "서울특별시", "value": 2}],
        "share": {"base": "전국"},
        "note": "전국",
    }
    d.qa.figures.label_area(result, "서울·인천·경기")
    assert result["region"] == result["split"][0]["region"] == "서울·인천·경기"
    assert result["share"]["base"] == "서울·인천·경기"
    assert result["split"][1]["region"] == "서울특별시" and result["note"] == "전국"


@pytest.mark.parametrize("sex", ["남", "여"])
def test_table_scope_gives_the_sex_only_when_it_is_the_asked_one(sex: str) -> None:
    entry = {"sex": sex, "target": "유학생"}
    assert d.table_scope(entry, {"sex": sex}) == {"table_target": "유학생", "table_sex": sex}
    assert d.table_scope(entry, {"sex": None}) == {"table_target": "유학생"}


@pytest.mark.needs_data
def test_chosen_table_answers_with_its_total_when_no_word_names_a_cell(
    fake_table, monkeypatch
) -> None:
    fake_table["tables"]["NAT"] = (NATURALIZED, 1, "시군구")
    fake_table["units"]["NAT"] = ("명", True)
    title = {"tbl_nm": "이전국적별 한국국적을 취득한 자(계)"}
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: title)
    question = "귀화한 사람 통계 찾아줘"
    parsed = {**BASE, "indicator": "", "term": ""}
    assert d.build("NAT", question, parsed) == (None, "질문의 말과 맞는 칸이 없음")
    spec, why = d.build("NAT", question, parsed, slots={"table_chosen": True})
    assert spec is not None, why
    assert spec["sources"][0]["filters"] == {"c2_id": "T"}


SURVEY = [
    d.Dim(0, "항목", {"T1": "비율"}),
    d.Dim(
        1, "특성별", {"00": "전체", "01": "남성", "02": "여성", "08": "입소 시설", "03": "사할린"}
    ),
    d.Dim(2, "이용 여부", {"0": "사례수", "1": "이용한 적 있음", "2": "이용한 적 없음"}),
]
SURVEY_NAME = "기관 및 시설 이용 여부 - 보건소"


@pytest.fixture
def survey(fake_table, monkeypatch) -> dict:
    fake_table["tables"]["USE"] = (SURVEY, None, "전국")

    def unit(tbl_id, item, cells=None):
        return ("명", True) if (cells or {}).get(2) == ["0"] else ("%", False)

    monkeypatch.setattr(d, "_unit", unit)
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: {"tbl_nm": SURVEY_NAME})
    monkeypatch.setattr(indicators, "_survey_of", lambda tbl_id: "사할린동포실태조사")
    return {**BASE, "indicator": "", "term": "", "regions": []}


def _survey_spec(parsed: dict, question: str = "통계 찾아줘", **slots) -> dict:
    spec, why = d.build("USE", question, parsed, slots={"table_chosen": True, **slots})
    assert spec is not None, why
    return spec


@pytest.mark.parametrize(
    "question",
    [
        "통계 찾아줘",
        "기관 및 시설 이용 여부 통계 찾아줘",  # 표 이름의 '시설'은 '입소 시설' 칸이 아니다
        "사할린동포 시설 이용 여부 알려줘",  # 조사 이름의 '사할린동포'는 '사할린' 칸이 아니다
    ],
)
def test_chosen_survey_is_answered_with_every_answer_share(survey, question) -> None:
    spec = _survey_spec(survey, question)
    op = spec["parts_op"]
    assert spec["name"] == SURVEY_NAME
    assert op["op"] == "list" and op["labels"] == ["이용한 적 있음", "이용한 적 없음"]
    assert op["others"] == [["0", "사례수", "명"]]
    assert spec["sources"][0]["by_sex"]["계"] == {"filters": {"c1_id": "00"}}


def test_survey_is_answered_only_for_a_chosen_or_fully_named_table(survey) -> None:
    assert d.build("USE", "시설 이용 통계", survey)[0] is None
    spec, why = d.build("USE", "2025년 기관 및 시설 이용 여부 - 보건소", survey)
    assert spec is not None and spec["parts_op"]["survey"], why


def test_survey_with_a_named_answer_is_not_listed(survey) -> None:
    spec = d.build("USE", "이용한 적 없음 통계", survey, slots={"table_chosen": True})[0]
    assert not (spec or {}).get("parts_op")


SHARES = {"계": {"1": 80.0, "2": 17.2, "0": 2434}, "남": {"1": 78.3, "2": 18.4, "0": 830}}
SHARES["여"] = {"1": 80.9, "2": 16.5, "0": 1604}


def _survey_values(monkeypatch) -> None:
    def value(spec, region, year, sex="계", ages=None):
        code = spec["sources"][0]["filters"]["c2_id"]
        return {
            "status": "ok", "value": SHARES[sex][code], "unit": spec["unit"], "year": year,
            "region": "전국", "source": "재외동포청", "basis": "공표 값", "tbl_id": "USE",
            "url": "u",
        }  # fmt: skip

    monkeypatch.setattr(lookup, "value", value)
    monkeypatch.setattr(lookup, "_years", lambda src: (2025, 2025))


def test_survey_answer_shows_shares_and_the_number_of_cases(survey, monkeypatch) -> None:
    _survey_values(monkeypatch)
    res = d.parts_answer({**survey, "year": 2025}, _survey_spec(survey), "통계 찾아줘")
    lines = res["answer"].splitlines()
    assert lines[0].endswith("응답 비율이 가장 높은 것은 '이용한 적 있음'(80%)입니다.")
    assert lines[2:5] == ["- 이용한 적 있음: 80%", "- 이용한 적 없음: 17.2%", "- 사례수: 2,434명"]
    chart = charts.build(res["result"])
    assert chart["unit"] == "%" and [r["value"] for r in chart["rows"]] == [80.0, 17.2]


@pytest.mark.parametrize(("question", "split"), [("남녀 비교해줘", False), ("나눠서 보여줘", True)])
def test_survey_answer_puts_both_sexes_side_by_side(survey, monkeypatch, question, split) -> None:
    _survey_values(monkeypatch)
    parsed = {**survey, "year": 2025, "split_sex": split}
    res = d.parts_answer(parsed, _survey_spec(survey), question)
    assert "- 이용한 적 있음: 남성 78.3%, 여성 80.9%" in res["answer"]
    assert "- 사례수: 남성 830명, 여성 1,604명" in res["answer"]
    chart = charts.build(res["result"])
    assert chart["type"] == "group" and chart["series"] == ["남성", "여성"]
    assert chart["rows"][0]["values"] == [78.3, 80.9]
    Chart(**chart)


def test_long_survey_lists_only_the_largest_answers(survey, fake_table, monkeypatch) -> None:
    cells = {"0": "사례수", **{str(i): f"바라는 점 {i}" for i in range(1, 31)}}
    fake_table["tables"]["USE"] = ([*SURVEY[:2], d.Dim(2, "바라는 점", cells)], None, "전국")
    _survey_values(monkeypatch)
    monkeypatch.setitem(SHARES, "계", {"0": 2434, **{str(i): 31.0 - i for i in range(1, 31)}})
    res = d.parts_answer({**survey, "year": 2025}, _survey_spec(survey), "통계 찾아줘")
    assert "- 그 밖의 응답 10개" in res["answer"]
    assert len(res["result"]["categories"]) == 30


def test_not_doing_cell_needs_a_question_that_says_so(fake_table, monkeypatch) -> None:
    commute = [
        d.Dim(
            0, "항목", {"T0": "12세 이상 인구-계", "T1": "통근·통학 안함", "T2": "통근·통학함-계"}
        ),
        d.Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"}),
    ]
    fake_table["tables"]["GO"] = (commute, 1, "시군구")
    fake_table["units"]["GO"] = ("명", True)
    title = {"tbl_nm": "통근·통학 유형별 인구(12세 이상)"}
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: title)

    def item(question: str) -> str:
        spec, why = d.build("GO", question, {**BASE, "indicator": "", "term": ""})
        assert spec is not None, why
        return spec["sources"][0]["item_id"]

    assert item("2025년 통근·통학 인구") == "T2"
    assert item("2025년 통근·통학 안함 인구") == "T1"


def test_word_naming_a_cell_of_another_axis_is_not_part_of_an_item_name() -> None:
    dims = [
        d.Dim(0, "항목", {"T1": "승용차", "T2": "통근·통학차량"}),
        d.Dim(1, "통근·통학여부별", {"0": "계", "1": "통근", "2": "통학"}),
    ]
    title = "통근·통학별/이용 교통수단별 인구"
    assert d._text_hits("2025년 통근 인구", dims, set(), title) == {1: ["1"]}
    assert d._text_hits("2025년 통근·통학차량 인구", dims, set(), title)[0] == ["T2"]


def test_table_of_one_region_is_read_for_that_region(monkeypatch) -> None:
    kinds = {"서울특별시": "시도", "서울": "시도", "경기": "시도"}

    def resolve(name):
        kind = kinds.get(name)
        return {"status": "ok", "kind": kind} if kind else {"status": "unknown_region"}

    monkeypatch.setattr(indicators, "resolve_region", resolve)
    cells = {"11": "서울특별시", "11010": "종로구"}
    monkeypatch.setattr(d, "schema", lambda t: ([d.Dim(1, "행정구역별", cells)], 1, "시군구"))
    assert d.only_region("S", "서울특별시") == "서울특별시"
    assert d.only_region("S", "서울·경기") is None
    assert d.only_region("S", "유학생") is None
    whole = {"00": "전국", **cells}
    monkeypatch.setattr(d, "schema", lambda t: ([d.Dim(1, "행정구역별", whole)], 1, "시군구"))
    assert d.only_region("S", "서울특별시") is None


@pytest.mark.parametrize(
    ("question", "parsed", "slots", "unasked"),
    [
        ("2025년 통근 인구", {}, {}, True),
        ("2025년 경기 통근 인구", {}, {}, False),
        ("2025년 통근 인구", {"regions": ["서울"]}, {}, False),
        ("2025년 통근 인구", {}, {"table_chosen": True}, False),
        ("2025년 통근 인구", {}, {"table_target": "유학생"}, False),
    ],
)
def test_partial_area_table_does_not_answer_a_nationwide_question(
    monkeypatch, question, parsed, slots, unasked
) -> None:
    def resolve(name):
        known = name in ("서울", "경기")
        return {"status": "ok", "kind": "시도"} if known else {"status": "unknown_region"}

    monkeypatch.setattr(indicators, "resolve_region", resolve)
    slots = {"table_target": "서울·경기", **slots}
    assert d._unasked_area(question, parsed, slots) is unasked


def _sex_table_list(monkeypatch, tables: dict[str, str]) -> None:
    async def load_tables():
        return [{"tbl_id": t, "sex_tables": tables} for t in tables.values()]

    monkeypatch.setattr(d.search, "load_tables", load_tables)


def _nationality(tbl_id: str) -> tuple:
    code = {"ALL": "T", "M": "T", "F": "S"}[tbl_id]  # 여자 표만 합계 코드가 다르다
    cells = {code: "합계", "CN": "중국", **({"VN": "베트남"} if tbl_id == "M" else {})}
    return [d.Dim(0, "항목", {"A1": "외국인"}), d.Dim(2, "국적별", cells)], None, "시도"


def test_statistics_split_into_sex_tables_read_the_same_cell_per_sex(monkeypatch) -> None:
    _sex_table_list(monkeypatch, {"계": "ALL", "남": "M", "여": "F"})
    monkeypatch.setattr(d, "schema", _nationality)
    source = {"table": "ALL", "item_id": "A1", "filters": {"c2_id": "T"}}
    spec = {"name": "기타 외국인 수", "kind": "count", "sources": [source], "fixed": {"sex": "계"}}
    got = asyncio.run(d.with_sex_tables(spec, "ALL"))
    by_sex = got["sources"][0]["by_sex"]
    assert by_sex["남"] == {"table": "M", "filters": {"c2_id": "T"}, "item_id": "A1"}
    assert by_sex["여"] == {"table": "F", "filters": {"c2_id": "S"}, "item_id": "A1"}
    assert by_sex["계"] == {} and "sex" not in got["fixed"]
    assert spec["fixed"] == {"sex": "계"} and "by_sex" not in source


def test_sex_tables_without_the_same_cell_are_not_paired(monkeypatch) -> None:
    _sex_table_list(monkeypatch, {"남": "M", "여": "F"})
    monkeypatch.setattr(d, "schema", _nationality)
    source = {"table": "M", "item_id": "A1", "filters": {"c2_id": "VN"}}  # 여자 표에 없는 칸
    spec = {"name": "n", "kind": "count", "sources": [source], "fixed": {"sex": "남"}}
    assert asyncio.run(d.with_sex_tables(spec, "M")) is spec


@pytest.mark.needs_data
def test_words_of_the_table_group_do_not_pick_a_cell(fake_table, monkeypatch) -> None:
    cells = [*NATURALIZED[:2], d.Dim(2, "국적별", {"T": "합계", "CN": "중국", "ET": "기타"})]
    fake_table["tables"]["OTH"] = (cells, 1, "시군구")
    fake_table["units"]["OTH"] = ("명", True)
    title = {"tbl_nm": "한국국적을 가지지 않은 자-기타 외국인(남)"}
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: title)
    parsed = {**BASE, "indicator": "", "term": ""}
    slots = {"table_target": "기타 외국인"}
    spec, why = d.build("OTH", "2024년 기타 외국인 수", parsed, slots=slots)
    assert spec is not None, why
    assert spec["sources"][0]["filters"] == {"c2_id": "T"}
    spec, _ = d.build("OTH", "2024년 기타 외국인 중 중국 국적", parsed, slots=slots)
    assert spec["sources"][0]["filters"] == {"c2_id": "CN"}


GROUP_CELLS = [
    d.Dim(0, "항목", {"A4": "외국인"}),
    d.Dim(1, "행정구역(시군구)별", {"00": "합계", "11": "서울특별시"}),
    d.Dim(2, "국적별", {"T": "합계", "CN": "중국", "VN": "베트남"}),
]


@pytest.mark.needs_data
@pytest.mark.parametrize(
    ("title", "group", "name"),
    [
        ("한국국적을 가지지 않은 자-기타 외국인(남)", "기타 외국인", "기타 외국인 수"),
        ("한국국적을 취득한 자-기타(계)(2007~2015)", "기타", "한국국적을 취득한 자 중 기타 수"),
    ],
)
def test_table_of_one_group_is_named_by_that_group(
    fake_table, monkeypatch, title: str, group: str, name: str
) -> None:
    fake_table["tables"]["G"] = (GROUP_CELLS, 1, "시군구")
    fake_table["units"]["G"] = ("명", True)
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: {"tbl_nm": title})
    monkeypatch.setattr(indicators, "resolve_region", lambda n: {"status": "unknown_region"})
    slots = {"table_chosen": True, "table_target": group}
    spec, why = d.build(
        "G", "통계 찾아줘", {**BASE, "indicator": "", "term": "", "regions": []}, slots=slots
    )
    assert spec is not None, why
    assert spec["name"] == name and "name_cells" not in spec


def test_group_name_keeps_the_narrowed_cell() -> None:
    title = "한국국적을 가지지 않은 자-기타 외국인(남)"
    assert d._group_name("기타 외국인", "중국 국적자 수", title, False) == (
        "기타 외국인 중 중국 국적자 수"
    )


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("통근·통학 인구(12세 이상) 통근 수", "통근 인구(12세 이상) 수"),
        ("통근함 통근·통학 인구", "통근 인구"),
        ("통근·통학함 통근·통학 인구", "통근·통학 인구"),
        ("통근·통학 인구(12세 이상) 수", "통근·통학 인구(12세 이상) 수"),
        ("유학생 수", "유학생 수"),
    ],
)
def test_name_keeps_only_the_picked_one_of_two(name, shown) -> None:
    assert d._one_of_joined(name) == shown


@pytest.mark.parametrize(
    ("question", "found"),
    [
        ("2025년 통근 인구", ("통근", "통근·통학지")),
        ("2025년 통학 인구", ("통학", "통근·통학지")),
        ("2025년 통근통학 인구", None),
        ("2025년 12세 이상 인구", None),
    ],
)
def test_question_naming_one_of_two_joined(question, found) -> None:
    assert d.one_of_joined(question, "통근·통학지-계") == found


def test_joined_total_does_not_answer_for_one_of_the_two(fake_table, monkeypatch) -> None:
    places = {"0": "통근·통학 인구(12세 이상)-계", "11": "서울특별시"}
    going = [
        d.Dim(0, "항목", {"T": "인구(계)"}),
        d.Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"}),
        d.Dim(2, "통근통학지", places),
    ]
    fake_table["tables"]["GO"] = (going, 1, "시군구")
    fake_table["units"]["GO"] = ("명", True)
    title = {"tbl_nm": "통근·통학지별 통근·통학 인구(12세 이상)"}
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: title)
    parsed = {**BASE, "indicator": "", "term": ""}
    spec, why = d.build("GO", "2025년 통근 인구", parsed, {0: "T", 2: "0"})
    assert spec is None and why == "질문은 '통근'만 물었는데 둘을 합친 '통근·통학' 칸"
    spec, why = d.build("GO", "2025년 통근통학 인구", parsed, {0: "T", 2: "0"})
    assert spec is not None, why


RIDES = [("T0", "통근·통학 인구(12세 이상)-계"), ("T1", "승용차"), ("T3", "복합수단")]


@pytest.mark.parametrize(
    ("question", "item", "read_as", "kept"),
    [
        ("2025년 통학 인구", "T3", [], "T0"),  # 물은 말은 다른 칸이 다 담았다
        ("2025년 승용차 통학 인구", "T1", [], "T1"),
        ("2025년 자가용 통학 인구", "T1", [], "T1"),  # 남은 말 '자가용'을 이 칸으로 읽었다
        ("2025년 통학 인구", "T1", [("통학", "승용차")], "T1"),
        ("2025년 통학 인구", "T0", [], "T0"),
    ],
)
def test_cell_the_question_did_not_ask_for_goes_back_to_the_total(
    question, item, read_as, kept
) -> None:
    groups = [
        cell_pick.Group(0, "항목", RIDES),
        cell_pick.Group(2, "통근·통학여부별", [("0", "계"), ("1", "통근"), ("2", "통학")]),
    ]
    picked = cell_pick.Picked(forced={0: item, 2: "2"}, read_as=read_as)
    dropped = d.drop_unasked_picks(question, picked, groups, "이용 교통수단별 인구(12세 이상)")
    assert picked.forced == {0: kept, 2: "2"}
    assert dropped == ([] if kept == item else ["복합수단"])


@pytest.mark.parametrize(
    ("question", "items", "asked"),
    [
        ("다문화가구 수", ["다문화가구_계", "한국인배우자"], True),
        ("다문화가구원 몇 명", ["다문화가구_계"], False),  # 사람 수를 물었다
        ("평균 가구원 수 알려줘", ["일반가구", "평균 가구원 수"], True),
        ("1인 가구 수", ["일반가구", "평균 가구원 수"], False),
    ],
)
def test_statistic_asked_by_the_name_of_an_item(monkeypatch, question, items, asked) -> None:
    dims = [d.Dim(0, "항목", {f"T{i}": name for i, name in enumerate(items)})]
    monkeypatch.setattr(d, "schema", lambda tbl_id: (dims, None, "시도"))
    assert d._asked_in_items("DT_X", question) is asked


def test_unit_left_blank_follows_the_name_of_the_value() -> None:
    dims = [d.Dim(0, "항목", {"T1": "기대수명(출생시 기대여명)", "T2": "평균연령", "T3": "성비"})]
    units = [d._name_unit(d.Plan(pick={0: code}), dims, "") for code in ("T1", "T2", "T3")]
    assert units == ["년", "세", ""]


@pytest.mark.usefixtures("commute")
def test_sum_for_two_regions_answers_each_region(monkeypatch) -> None:
    # 12/05: '충남과 충북 …'의 칸 합을 첫 지역만 계산하고 나머지 지역을 말없이 버렸다
    def value(spec, region, year, sex="계", ages=None):
        code = spec["sources"][0]["item_id"]
        times = 2 if region == "부산광역시" else 1
        base = {"status": "ok", "unit": "명", "region": region, "source": "출처", "basis": "기준"}
        return {**base, "value": VALUES[code] * times, "tbl_id": "DT_1PL1502", "url": "u"}

    monkeypatch.setattr(lookup, "value", value)
    res = answer_for(
        "2010년 걸어서나 자전거로 출퇴근 통학한 사람은 몇 명이야?",
        regions=["서울특별시", "부산광역시"],
    )
    first = res["answer"].split("\n")[0]
    assert first.startswith(
        "2010년 지역별 걸어서·자전거 통근 통학 인구: 서울특별시 8명, 부산광역시 16명입니다."
    )
    assert "부산광역시가 서울특별시보다 8명 많습니다 (2.0배)." in first
    assert "[서울특별시]" in res["answer"] and "[부산광역시]" in res["answer"]
    assert res["answer"].count("출처:") == 1
    assert [p["region"] for p in res["result"]["split"]] == ["서울특별시", "부산광역시"]


@pytest.mark.usefixtures("commute")
def test_sum_for_a_group_uses_the_total_of_its_regions(monkeypatch) -> None:
    regions = ["서울특별시", "부산광역시"]
    label = "서울특별시 + 부산광역시"

    def value(spec, region, year, sex="계", ages=None):
        assert region == indicators.RegionSet(label, tuple(regions))
        code = spec["sources"][0]["item_id"]
        return {
            "status": "ok", "unit": "명", "region": label, "source": "출처", "basis": "기준",
            "value": VALUES[code] * 3, "tbl_id": "DT_1PL1502", "url": "u",
        }  # fmt: skip

    monkeypatch.setattr(lookup, "value", value)
    res = answer_for(
        "2010년 서울과 부산을 합쳐 걸어서나 자전거로 출퇴근 통학한 사람은 몇 명이야?",
        regions=regions,
        aggregate="sum",
    )
    assert res["result"]["region"] == label
    assert res["result"]["value"] == 24
