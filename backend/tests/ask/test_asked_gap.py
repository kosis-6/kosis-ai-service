import pytest

from app.services.ask import asked_gap

USER = {"indicator": "user", "regions": "user", "period": "user", "sex": "default"}


def _trend(start: int, end: int, region: str = "부산광역시") -> dict:
    return {
        "status": "ok",
        "indicator": "출생아 수",
        "region": region,
        "series": [{"year": y, "value": 1} for y in range(start, end + 1)],
    }


def _value(year: int, region: str = "부산광역시") -> dict:
    return {"status": "ok", "indicator": "출생아 수", "region": region, "year": year, "value": 1}


def _res(parsed: dict, result: dict, answer: str = "") -> dict:
    return {"status": "ok", "parsed": parsed, "result": result, "answer": answer}


def test_trend_shorter_than_asked_period() -> None:
    parsed = {"type": "trend", "regions": ["부산"], "start_year": 2015, "end_year": 2025}
    lines = asked_gap.gaps(
        _res(parsed, _trend(2017, 2023)), "2015~2025년 부산 출생아 수 추이", USER
    )
    assert lines == [
        "질문하신 기간은 2015~2025년이지만, 자료가 있는 2017~2023년 기준으로 답했습니다."
    ]


def test_value_year_differs_from_asked_year() -> None:
    parsed = {"type": "value", "regions": ["부산"], "year": 2025}
    lines = asked_gap.gaps(_res(parsed, _value(2024)), "2025년 부산 출생아 수", USER)
    assert lines == ["질문하신 기간은 2025년이지만, 자료가 있는 2024년 기준으로 답했습니다."]


@pytest.mark.parametrize(
    ("question", "sources", "result"),
    [
        ("2015~2025년 부산 출생아 수 추이", USER, _trend(2015, 2025)),  # 같음
        ("최근 5년 부산 출생아 수 추이", USER, _trend(2019, 2023)),  # 상대 기간
        ("부산 출생아 수 추이", {**USER, "period": "default"}, _trend(2019, 2023)),  # 기본 기간
    ],
)
def test_no_period_notice(question: str, sources: dict, result: dict) -> None:
    parsed = {"type": "trend", "regions": ["부산"], "start_year": 2015, "end_year": 2025}
    assert asked_gap.gaps(_res(parsed, result), question, sources) == []


def test_region_missing_from_answer() -> None:
    parsed = {"type": "value", "regions": ["부산"], "year": 2024}
    lines = asked_gap.gaps(_res(parsed, _value(2024, "전국")), "2024년 부산 출생아 수", USER)
    assert lines == ["질문하신 부산 자료는 찾지 못해 전국 값으로 답했습니다."]


def test_region_not_checked_when_default() -> None:
    parsed = {"type": "value", "regions": ["전국"], "year": 2024}
    sources = {**USER, "regions": "default"}
    assert (
        asked_gap.gaps(_res(parsed, _value(2024, "서울특별시")), "2024년 출생아 수", sources) == []
    )


@pytest.mark.parametrize(
    ("notice", "answer"),
    [
        ("2024년 값으로 답했습니다.", ""),
        (None, "가장 최근 자료인 2024년 기준으로 답했습니다. 부산광역시 출생아 수는 1명입니다."),
    ],
)
def test_skips_what_was_already_told(notice: str | None, answer: str) -> None:
    parsed = {"type": "value", "regions": ["부산"], "year": 2025}
    res = _res(parsed, _value(2024), answer)
    assert asked_gap.gaps(res, "2025년 부산 출생아 수", USER, notice) == []


def test_year_in_answer_body_does_not_count_as_told() -> None:
    parsed = {"type": "value", "regions": ["부산"], "year": 2025}
    res = _res(parsed, _value(2024), "부산광역시의 2024년 출생아 수는 1명입니다.")
    assert asked_gap.gaps(res, "2025년 부산 출생아 수", USER) != []


@pytest.mark.parametrize("kind", ["rank", "composition", "other"])
def test_other_answer_types_are_not_compared(kind: str) -> None:
    parsed = {"type": kind, "regions": ["부산"], "year": 2025}
    assert asked_gap.gaps(_res(parsed, _value(2024)), "2025년 부산 출생아 수", USER) == []


def test_not_ok_answers_are_not_compared() -> None:
    parsed = {"type": "value", "regions": ["부산"], "year": 2025}
    res = {**_res(parsed, _value(2024)), "status": "out_of_range"}
    assert asked_gap.gaps(res, "2025년 부산 출생아 수", USER) == []


def test_compare_reads_regions_from_values() -> None:
    parsed = {"type": "compare", "regions": ["서울", "부산"], "year": 2024}
    result = {
        "status": "ok",
        "indicator": "총인구",
        "year": 2024,
        "values": [{"region": "서울특별시", "value": 1}, {"region": "대구광역시", "value": 1}],
    }
    lines = asked_gap.gaps(_res(parsed, result), "2024년 서울과 부산 인구 비교", USER)
    assert lines == ["질문하신 부산 자료는 찾지 못해 서울특별시, 대구광역시 값으로 답했습니다."]


def test_split_by_region_covers_every_asked_region() -> None:
    parsed = {"type": "trend", "regions": ["부산", "서울"], "start_year": 2020, "end_year": 2024}
    result = {"status": "ok", "split": [_trend(2020, 2024), _trend(2020, 2024, "서울특별시")]}
    assert asked_gap.gaps(_res(parsed, result), "2020~2024년 부산 서울 추이", USER) == []
