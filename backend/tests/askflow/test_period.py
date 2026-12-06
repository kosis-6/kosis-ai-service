from datetime import date

import pytest

from app.askflow.plan.period import resolve, spec_errors

TODAY = date(2026, 12, 4)
YEARLY = {"A": list(range(2000, 2026))}  # 2000~2025
WITH_MONTHS = {"A": list(range(2015, 2026)), "M": [202601 + i for i in range(11)]}  # ~2026-11
CENSUS = {"F": [2015, 2020, 2025]}  # 5년 주기


def test_latest_year():
    r = resolve({"kind": "latest"}, YEARLY, TODAY)
    assert (r.grain, r.periods) == ("year", [2025])


def test_latest_month_when_asked():
    r = resolve({"kind": "latest", "grain": "month"}, WITH_MONTHS, TODAY)
    assert (r.grain, r.periods) == ("month", [202611])


def test_latest_defaults_to_month_when_table_has_months():  # 결정 B5
    assert resolve({"kind": "latest"}, WITH_MONTHS, TODAY).periods == [202611]
    assert resolve({"kind": "latest", "grain": "year"}, WITH_MONTHS, TODAY).periods == [2025]


def test_month_kinds():
    months = {
        "M": [202401 + i for i in range(12)]
        + [202501 + i for i in range(12)]
        + [202601 + i for i in range(11)]
    }
    r = resolve({"kind": "month_of", "month": 12, "years_ago": 1}, months, TODAY)  # 작년 12월
    assert r.periods == [202512]
    r = resolve(
        {"kind": "month_range", "from_month": 1, "to_month": 3, "years_ago": 1}, months, TODAY
    )
    assert r.periods == [202501, 202502, 202503]
    assert resolve({"kind": "last_month"}, months, TODAY).periods == [202611]
    assert resolve({"kind": "last_n_months", "n": 3}, months, TODAY).periods == [
        202609,
        202610,
        202611,
    ]
    assert resolve({"kind": "same_month_last_year"}, months, TODAY).periods == [202511]
    r = resolve({"kind": "month_of", "month": 12}, months, TODAY)  # 올해 12월은 아직 없음
    assert r.periods == [202611] and r.changed


def test_quarter_uses_quarter_data_or_three_months():
    q = resolve({"kind": "quarter", "quarter": 3}, {"Q": [202601, 202602, 202603]}, TODAY)
    assert (q.grain, q.periods) == ("quarter", [202603])
    m = resolve({"kind": "quarter", "quarter": 2, "year": 2026}, WITH_MONTHS, TODAY)
    assert m.periods == [202604, 202605, 202606] and "월 3개" in m.note


def test_last_year_is_calendar_year_minus_one():
    assert resolve({"kind": "last_year"}, YEARLY, TODAY).periods == [2025]


def test_last_year_missing_uses_nearest_and_says_so():
    r = resolve({"kind": "last_year"}, {"A": [2018, 2019, 2020]}, TODAY)
    assert r.periods == [2020] and r.missing == [2025] and "2020" in r.changed


def test_years_ago_is_calendar():  # '재작년' = 2024, '10년 전' = 2016 (오늘 2026)
    assert resolve({"kind": "years_ago", "n": 2}, YEARLY, TODAY).periods == [2024]
    assert resolve({"kind": "years_ago", "n": 10}, YEARLY, TODAY).periods == [2016]


def test_last_n_years():
    assert resolve({"kind": "last_n_years", "n": 5}, YEARLY, TODAY).periods == [
        2021,
        2022,
        2023,
        2024,
        2025,
    ]


def test_census_gaps_kept_and_reported():
    r = resolve({"kind": "range", "from": 2015, "to": 2025}, CENSUS, TODAY)
    assert r.periods == [2015, 2020, 2025]
    assert len(r.missing) == 8 and r.note


def test_this_year_uses_months_when_no_annual():
    r = resolve({"kind": "this_year"}, WITH_MONTHS, TODAY)
    assert r.grain == "month" and r.periods[0] == 202601 and r.periods[-1] == 202611


def test_month():
    assert resolve({"kind": "month", "year": 2026, "month": 11}, WITH_MONTHS, TODAY).periods == [
        202611
    ]


@pytest.mark.parametrize(
    "spec",
    [
        {"kind": "yesterday"},
        {"kind": "years_ago"},
        {"kind": "years_ago", "n": "5"},
        {"kind": "range", "from": 2020, "to": 2010},
        {"kind": "month", "year": 2026, "month": 13},
        {"kind": "month_range", "from_month": 5, "to_month": 2},
        {"kind": "quarter", "quarter": 5},
        {"kind": "month_of", "month": 3, "years_ago": "1"},
        "작년",
    ],
)
def test_bad_specs(spec):
    assert spec_errors(spec)


def test_years_from():
    r = resolve({"kind": "years_from", "year": 2010, "n": 5}, YEARLY, TODAY)
    assert r.periods == [2010, 2011, 2012, 2013, 2014, 2015]
