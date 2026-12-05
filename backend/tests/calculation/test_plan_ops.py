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
