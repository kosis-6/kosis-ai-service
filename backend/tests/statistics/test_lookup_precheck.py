import pytest

from app.core.stats_db import StatsTableMissing
from app.services.calculation.values import trend_values
from app.services.statistics import lookup
from app.services.statistics.queries import lookup_precheck

YEARS = {
    "DT_1B8000H": (1990, 2025),
    "DT_1B81A23": (2000, 2025),
    "INH_1B8000F_01": (1970, 2025),
    "DT_1B81A03": (2000, 2025),
    "DT_1IN1503": (2015, 2025),
}

KINDS = {"전국": ("00", "전국"), "부산": ("21", "시도"), "해운대구": ("21090", "시군구")}

AGE_LABELS = (("000", "합계"), ("020", "15~19세"), ("025", "20~24세"), ("030", "25~29세"))

TWENTIES = [(20, 29)]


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
    monkeypatch.setattr(trend_values, "_lookup_span", lambda *a: (1990, 2025))


def check(indicator, regions, y0, y1=None, sex="계", ages=None, survey=None):
    return lookup_precheck.precheck(
        indicator, regions, y0, y0 if y1 is None else y1, sex=sex, ages=ages, survey=survey
    )


@pytest.mark.parametrize(
    ("regions", "y0", "y1", "sex", "table", "item"),
    [
        (["부산"], 2024, None, "계", "DT_1B8000H", "T10"),
        (["해운대구"], 2024, None, "계", "DT_1B81A23", "T1"),
        (["해운대구"], 2024, None, "남", "DT_1B81A03", "T2"),
        (["전국"], 1980, None, "계", "INH_1B8000F_01", "T1"),
        (["부산"], 2020, 2024, "계", "DT_1B8000H", "T10"),
        (["부산", "해운대구"], 2024, None, "계", "DT_1B81A23", "T1"),
    ],
    ids=["시도", "시군구", "성별", "전국만", "연도구간", "지역단위섞임"],
)
def test_births_use_dictionary_table(regions, y0, y1, sex, table, item):
    r = check("출생아 수", regions, y0, y1, sex=sex)
    assert (r.route, r.reason) == ("dict", None)
    assert (r.table, r.item) == (table, item)


def test_missing_year_uses_latest_year():
    r = check("출생아 수", ["부산"], None)
    assert (r.route, r.table, r.item, r.year) == ("dict", "DT_1B8000H", "T10", 2025)


def test_census_population_with_age_uses_alt_table():
    r = check("총인구", ["부산"], 2020, ages=TWENTIES, survey="인구총조사")
    assert (r.route, r.reason) == ("dict_alt", None)
    assert (r.table, r.item, r.age_codes) == ("DT_1IN1503", "T00", ["025", "030"])


def test_population_without_survey_goes_population_path():
    r = check("총인구", ["부산"], 2024)
    assert (r.route, r.reason, r.table) == ("dict_population", None, None)


@pytest.mark.parametrize(
    ("indicator", "sex", "ages", "survey", "reason"),
    [
        ("외국인 유학생 전공 분야", "계", None, None, "not_in_dict"),
        ("출생아 수", "계", TWENTIES, None, "no_age_split"),
        ("세대수", "남", None, None, "no_sex_split"),
        ("출생아 수", "계", None, "인구총조사", "no_survey_source"),
    ],
    ids=["사전에없음", "연령구분없음", "성별구분없음", "조사기준없음"],
)
def test_unsplit_condition_goes_search(indicator, sex, ages, survey, reason):
    r = check(indicator, ["부산"], 2024, sex=sex, ages=ages, survey=survey)
    assert (r.route, r.reason, r.table) == ("search", reason, None)


def test_year_before_table_range_goes_search():
    r = check("출생아 수", ["부산"], 1980)
    assert (r.route, r.reason, r.table) == ("search", "out_of_range", None)


def test_district_for_province_only_indicator_goes_search():
    r = check("혼인 외 출생아 수", ["해운대구"], 2024)
    assert (r.route, r.reason, r.table) == ("search", "no_region_level", None)


def test_out_of_range_lists_each_table_span():
    r = check("총인구", ["부산"], 2010, survey="인구총조사")
    assert (r.route, r.reason) == ("search", "out_of_range")
    assert sorted(r.spans) == [(1970, 1970), (2015, 2025)]


def test_missing_year_checks_region_level_first():
    r = check("삼태아 이상 출생아 수", ["부산"], None)
    assert (r.route, r.reason, r.table) == ("search", "no_region_level", None)


def test_table_not_loaded_goes_search(monkeypatch: pytest.MonkeyPatch):
    def not_loaded(tbl, items):
        raise StatsTableMissing(f"{tbl} 수치가 적재되지 않았습니다", tbl)

    monkeypatch.setattr(lookup, "_item_years", not_loaded)
    r = check("출생아 수", ["부산"], 2024)
    assert (r.route, r.reason, r.table) == ("search", "missing_data", None)


def test_survey_missing_from_question_goes_search():
    r = lookup_precheck.precheck("합계출산율", ["서울"], 2024, 2024, survey_missing="인구총조사")
    assert (r.route, r.reason, r.table) == ("search", "no_survey_source", None)
