"""물은 기간의 끝이 연간 자료 끝 해보다 뒤인 추이 (qa._period_tail).
올해는 월별 합을 따로 한 줄로, 미래는 장래추계가 있으면 추계(실적 아님을 밝힘), 없으면 잘라 낸
대안으로 답한다. 지난해가 빠졌으면 다른 통계표를 먼저 찾게 표시한다"""

from datetime import date

import pytest

from app.services import qa
from app.services.ask import ask_session
from app.services.statistics import indicators, lookup


class _Today(date):
    @classmethod
    def today(cls):
        return cls(2026, 11, 30)


SPEC = {"name": "사망자 수", "unit": "명"}


def _trend(last_year: int) -> dict:
    return {
        "status": "ok",
        "indicator": "사망자 수",
        "unit": "명",
        "kind": "count",
        "tbl_id": "DT_YEARLY",
        "region": "전국",
        "sex": "계",
        "series": [
            {"year": last_year - 1, "value": 100},
            {"year": last_year, "value": 110, "diff_from_prev": 10},
        ],
        "change": {"from_year": last_year - 1, "to_year": last_year, "diff": 10, "diff_unit": "명"},
        "notes": [],
    }


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch):
    monkeypatch.setattr(qa.figures, "date", _Today)


def _ytd(monkeypatch, value=90):
    out = {
        "year": 2026,
        "months": [1, 9],
        "label": "2026년 1~9월",
        "value": value,
        "prev_value": 80,
        "diff": value - 80,
        "rate": 12.5,
        "tbl_id": "DT_MONTHLY",
        "source": "월별 표",
        "basis": "",
        "url": "u",
    }
    monkeypatch.setattr(lookup, "year_to_date", lambda *a, **k: out)


def test_this_year_and_projection_fill_the_tail_without_changing_the_question(monkeypatch) -> None:
    _ytd(monkeypatch)
    proj = {
        "values": {2025: 95, 2026: 97, 2027: 99},
        "scenario": "중위 추계",
        "rounded": "천 명",
        "basis": "장래인구추계",
        "tbl_id": "DT_PROJ",
        "source": "추계 표",
        "url": "p",
    }
    monkeypatch.setattr(lookup, "projection_values", lambda *a, **k: proj)
    r = _trend(2025)
    qa._period_tail(r, SPEC, "전국", 2024, 2027, "계", None)

    assert "changed_condition" not in r  # 물은 기간을 모두 채웠다: 대안이 아니다
    assert r["this_year"]["label"] == "2026년 1~9월"
    assert r["projection"]["series"] == [
        {"year": 2027, "value": 99}
    ]  # 실적 있는 해 · 올해는 추계를 쓰지 않는다
    assert r["lead"].startswith(
        "2026년은 9월까지의 월별 값, 2027년은 아직 실적이 없어 장래인구추계"
    )
    assert any("실적(110명)과 달라" in n for n in r["notes"])  # 추계의 끝 실적 해 값이 실적과 다름
    assert {e["tbl_id"] for e in r["extra_sources"]} == {"DT_MONTHLY", "DT_PROJ"}

    lines = qa._body(r)
    assert "- 2026년 1~9월: 90명 (2025년 같은 기간 대비 +10명, +12.5%, 월별 자료)" in lines
    assert "- 2027년: 약 99명 (장래인구추계 중위 추계, 실적 아님)" in lines
    assert lines[-1].startswith("- 2024년 → 2025년 전체 변화")  # 전체 변화는 연간 실적만


def test_future_without_projection_is_cut_as_a_disclosed_change_without_table_search(
    monkeypatch,
) -> None:
    _ytd(monkeypatch)
    monkeypatch.setattr(lookup, "projection_values", lambda *a, **k: None)
    r = _trend(2025)
    qa._period_tail(r, SPEC, "전국", 2024, 2028, "계", None)

    cc = r["changed_condition"]
    assert (
        cc["name"] == "연도" and cc["to"] == "2024~2026년" and cc["applied"] == {"end_year": 2026}
    )
    assert "tables_first" not in cc  # 미래 해는 어느 표에도 실적이 없다
    assert r["lead"].startswith(
        "2027~2028년 사망자 수는 아직 오지 않은 해라 자료가 없어 2024~2026년으로"
    )


def test_missing_past_year_looks_in_other_tables_first(monkeypatch) -> None:
    monkeypatch.setattr(lookup, "year_to_date", lambda *a, **k: None)
    monkeypatch.setattr(lookup, "projection_values", lambda *a, **k: None)
    r = _trend(2024)
    qa._period_tail(r, SPEC, "전국", 2023, 2027, "계", None)

    cc = r["changed_condition"]
    assert cc["tables_first"] is True
    assert cc["asked"] == {"end_year": 2026}  # 미래 해는 빼고 찾는다
    assert cc["to"] == "2023~2024년"


def test_projection_is_not_used_for_one_sex_or_age_band(monkeypatch) -> None:
    _ytd(monkeypatch)
    called = []
    monkeypatch.setattr(lookup, "projection_values", lambda *a, **k: called.append(a))
    r = _trend(2025)
    qa._period_tail(r, SPEC, "전국", 2024, 2027, "남", None)
    assert not called and r["changed_condition"]["to"] == "2024~2026년"


def test_judge_period_reason_on_a_filled_tail_is_a_disclosed_change() -> None:
    res = {"result": {**_trend(2025), "projection": {"series": [{"year": 2027, "value": 1}]}}}
    assert ask_session._disclosed_change(res, {"reason": "기간이 다름"}) is True
    assert ask_session._disclosed_change(res, {"reason": "대상이 다름"}) is False
    assert (
        ask_session._disclosed_change({"result": _trend(2025)}, {"reason": "기간이 다름"}) is False
    )


@pytest.mark.needs_data
def test_birth_projection_values_are_people_not_thousands() -> None:
    sp = indicators.spec("출생아 수")
    nation = lookup.projection_values(sp, "전국", 2030, 2031)
    assert nation["tbl_id"] == "DT_1BPA004" and nation["scenario"] == "중위 추계"
    assert all(v >= 100_000 and v % 1000 == 0 for v in nation["values"].values())
    sido = lookup.projection_values(sp, "부산광역시", 2030, 2031)
    assert sido["tbl_id"] == "DT_1BPB004" and set(sido["values"]) == {2030, 2031}
    assert (
        lookup.projection_values(sp, "부산광역시 해운대구", 2030, 2031) is None
    )  # 시군구 추계 없음
    assert lookup.projection_values(indicators.spec("혼인 건수"), "전국", 2030, 2031) is None


@pytest.mark.needs_data
def test_year_to_date_compares_with_the_same_months_last_year() -> None:
    sp = indicators.spec("혼인 건수")
    src = sp["monthly_sources"][0]
    _, last = lookup._month_range(src["table"], lookup._items(src))
    year, month = last // 100, last % 100
    r = lookup.year_to_date(sp, "부산광역시", year)
    assert r["months"] == [1, month] and r["tbl_id"] == src["table"]
    prev = lookup.month_sum(sp, "부산광역시", year - 1, 1, month)["value"]
    assert r["prev_value"] == prev and r["diff"] == r["value"] - prev
    assert lookup.year_to_date(sp, "부산광역시", year - 1) is None  # 그해 월별이 끝난 해가 아님
    assert lookup.year_to_date(indicators.spec("총인구"), "전국", year) is None  # 건수 지표 아님
