"""어느 해인지 묻는 질문: 변화가 가장 컸던 해 · 기준을 넘거나 밑돈 첫 해 · 늘거나 줄기 시작한 해"""

import pytest

from app.services.qa import which_year


@pytest.mark.parametrize(
    ("question", "want"),
    [
        ("인구가 가장 많이 줄어든 해는?", {"kind": "change", "down": True, "rate": False}),
        ("출생아 수 감소율이 가장 큰 해는?", {"kind": "change", "down": True, "rate": True}),
        ("인구가 언제부터 줄기 시작했어?", {"kind": "begin", "down": True}),
    ],
)
def test_reads_the_change_that_was_asked(question, want):
    assert which_year.read(question) == want


def test_reads_the_line_that_was_passed():
    found = which_year.read("합계출산율이 1명 아래로 떨어진 해는?")
    assert (found["kind"], found["below"], found["value"]) == ("pass", True, 1)
    found = which_year.read("고령인구 비율이 20%를 넘은 건 언제야?")
    assert (found["kind"], found["below"], found["value"], found["label"]) == (
        "pass",
        False,
        20,
        "20%",
    )


@pytest.mark.parametrize("question", ["서울 인구 알려줘", "인구가 가장 많은 해는?"])
def test_other_questions_are_left_alone(question):
    assert which_year.read(question) is None


def trend(values, want):
    series, prev = [], None
    for year, value in enumerate(values, 2020):
        row = {"year": year, "value": value}
        if prev is not None:
            row["diff_from_prev"] = value - prev
            row["rate_from_prev"] = round((value - prev) / prev * 100, 2)
        series.append(row)
        prev = value
    return {"series": series, "asked": {"year_of": want}}


def test_biggest_change_is_by_amount_unless_the_rate_was_asked():
    values = [1000, 900, 400, 100]  # 준 수는 2022년, 준 비율은 2023년이 가장 크다
    want = {"kind": "change", "down": True}
    assert which_year.found(trend(values, {**want, "rate": False}))["first"]["year"] == 2022
    assert which_year.found(trend(values, {**want, "rate": True}))["first"]["year"] == 2023


def test_first_year_past_the_line_and_whether_it_lasted():
    want = {"kind": "pass", "below": True, "value": 1}
    out = which_year.found(trend([1.2, 0.9, 1.1, 0.8, 0.7], want))
    assert out["first"]["year"] == 2021
    assert not out["still"]
    assert out["again"]["year"] == 2023
    assert "first" not in which_year.found(trend([1.2, 1.3], want))


def test_year_it_began_to_fall():
    out = which_year.found(trend([100, 110, 105, 100], {"kind": "begin", "down": True}))
    assert out["first"]["year"] == 2022
    assert out["still"]
