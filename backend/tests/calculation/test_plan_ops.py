import asyncio

import pytest

from app.prompts import composite as composite_prompt
from app.prompts import plan_ops as prompt
from app.services.calculation.plans import plan_ops


def test_prompt_allows_region_names_and_keeps_other_rules():
    assert prompt.NO_REGION_NAMES in composite_prompt.SYSTEM
    assert prompt.NO_REGION_NAMES not in prompt.SYSTEM
    assert prompt.REGION_NAMES in prompt.SYSTEM
    assert "부산과 대구의 출생아 수 차이" in prompt.SYSTEM
    assert "1. 시점(years · from · to)" in prompt.SYSTEM
    assert prompt.SYSTEM.endswith("JSON 하나만 출력한다.")


def test_unasked_regions():
    steps = [{"op": "get", "regions": ["부산"]}, {"op": "get", "regions": ["대구광역시"]},
             {"op": "get", "regions": ["광주"]}, {"op": "get", "regions": "all"}]  # fmt: skip
    problems = plan_ops.unasked_regions("부산과 대구 차이", steps, {"regions": ["대구"]})
    assert problems == ["step 2: 질문에 없는 지역 '광주'"]


def test_unasked_years():
    steps = [{"op": "get", "years": ["2023", "2024"]}]
    assert plan_ops.unasked_years("2024년 출생아 수", steps) == [
        "질문에 없는 연도: 2023. latest-N을 사용하세요."
    ]
    assert plan_ops.unasked_years("2023년과 2024년 출생아 수", steps) == []


def test_year_span_allows_years_between():
    steps = [{"op": "get", "years": ["2020", "2021", "2022"]}]
    assert plan_ops.unasked_years("2020년부터 2022년까지 출생아 수", steps) == []
    assert plan_ops.unasked_years("2020~2022년 출생아 수", steps) == []
    assert plan_ops.unasked_years("2020년과 2022년 출생아 수", steps) == [
        "질문에 없는 연도: 2021. latest-N을 사용하세요."
    ]


REGION_DIFF = {
    "steps": [
        {"op": "get", "indicator": 0, "regions": ["부산"], "years": ["2024"], "why": "부산"},
        {"op": "get", "indicator": 0, "regions": ["대구"], "years": ["2024"], "why": "대구"},
        {"op": "combine", "a": 0, "b": 1, "how": "diff", "why": "부산 − 대구"},
    ],
    "answer": {"step": 2, "with": [0, 1]},
}


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> list:
    queue: list = []
    sent: list = []

    async def ask(text):
        sent.append(text)
        return queue.pop(0)

    monkeypatch.setattr(plan_ops, "_ask", ask)
    return [queue, sent]


def test_region_comparison_plan(answers):
    answers[0].append(REGION_DIFF)
    record: dict = {}
    out = asyncio.run(plan_ops.plan("2024년 부산과 대구 출생아 수 차이는?", ["출생아 수"],
                                    {"regions": ["부산", "대구"]}, record))  # fmt: skip
    assert [s["op"] for s in out["steps"]] == ["get", "get", "combine"]
    assert [s["regions"] for s in out["steps"][:2]] == [["부산"], ["대구"]]


def test_unasked_region_is_asked_again(answers):
    wrong = {**REGION_DIFF, "steps": [{**REGION_DIFF["steps"][0], "regions": ["서울"]},
                                      *REGION_DIFF["steps"][1:]]}  # fmt: skip
    answers[0] += [wrong, REGION_DIFF]
    record: dict = {}
    out = asyncio.run(plan_ops.plan("2024년 부산과 대구 출생아 수 차이는?", ["출생아 수"],
                                    {"regions": ["부산", "대구"]}, record))  # fmt: skip
    assert out is not None
    assert record["problems"] == [["step 0: 질문에 없는 지역 '서울'"]]
    assert "질문에 없는 지역 '서울'" in answers[1][1]


def test_rank_retries_when_resolved_year_is_replaced_with_latest(answers):
    get = {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]}
    rank = {"op": "rank", "of": 0, "top": 3}
    answers[0] += [
        {"steps": [get, rank], "answer": {"step": 1}},
        {"steps": [{**get, "years": ["2023"]}, rank], "answer": {"step": 1}},
    ]
    result = asyncio.run(plan_ops.plan("출생아 수 상위 3곳", ["출생아 수"], {"year": 2023}, {}))
    assert result["steps"][0]["years"] == ["2023"]
    assert "확정된 연도 2023" in answers[1][1]


@pytest.mark.parametrize(
    ("parsed", "text"),
    [
        ({"year": 2025}, "2025년"),
        ({"start_year": 2020, "end_year": 2023, "year": 2023}, "2020~2023년"),
        ({"start_year": 2019}, "2019년부터 최신 자료까지"),
        ({"start_year": 2021, "asked": {"recent": 5}}, "최근 5년"),
        ({"asked": {"latest": True}}, "최신 자료"),
        ({}, ""),
    ],
    ids=["한해", "구간", "끝열림", "최근N년", "최신", "없음"],
)
def test_asked_period_tells_the_planner_what_question_reading_decided(parsed, text):
    assert plan_ops.asked_period(parsed) == text


def test_asked_start_year_with_latest_passes():
    question, parsed = "2019년 대비 최근 출생아 수 증감", {"type": "trend", "start_year": 2019}
    get = {"op": "get", "indicator": 0, "years": ["2019", "latest"]}
    assert plan_ops.missing_years(question, [get], parsed) == []
    moved = {**get, "years": ["latest-6", "latest"]}
    assert plan_ops.missing_years(question, [moved], parsed) == [
        "조회 계획이 확정된 연도 2019를 읽지 않음"
    ]


def test_span_needs_only_both_ends():
    question, parsed = (
        "2020년부터 2023년까지 출생아 수 변화",
        {"start_year": 2020, "end_year": 2023},
    )
    assert (
        plan_ops.missing_years(question, [{"op": "get", "years": ["2020", "2023"]}], parsed) == []
    )
    assert plan_ops.missing_years(question, [{"op": "get", "years": ["2020~2023"]}], parsed) == []


def test_recent_years_are_left_to_latest():
    question, parsed = "최근 5년 출생아 수 추이", {"start_year": 2021, "asked": {"recent": 5}}
    assert (
        plan_ops.missing_years(question, [{"op": "get", "years": ["latest-4~latest"]}], parsed)
        == []
    )
    assert plan_ops.allowed_years(question, parsed) == set()


def test_unrelated_read_cannot_cover_the_rank_answer_period():
    steps = [
        {"op": "get", "years": ["2023"]},
        {"op": "get", "years": ["latest"]},
        {"op": "rank", "of": 1, "top": 3},
    ]
    assert plan_ops.missing_years("2023년 순위", steps, {"year": 2023}, 2)


def test_recent_series_and_recent_change_have_different_requirements():
    parsed = {"asked": {"recent": 5}}
    two_years = {"op": "get", "years": ["latest-4", "latest"]}
    assert plan_ops.missing_years("최근 5년 추이", [two_years], parsed)
    assert not plan_ops.missing_years(
        "최근 5년 변화", [two_years, {"op": "change", "of": 0}], parsed
    )


def test_year_decided_without_digits_must_be_read():
    latest = [{"op": "get", "years": ["latest"]}]
    assert plan_ops.missing_years("작년 출생아 수", latest, {"year": 2025}) == [
        "조회 계획이 확정된 연도 2025를 읽지 않음"
    ]
    assert (
        plan_ops.missing_years("작년 출생아 수", [{"op": "get", "years": ["2025"]}], {"year": 2025})
        == []
    )
