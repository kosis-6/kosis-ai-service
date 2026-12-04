"""'상위 N개 시도의 …' 질문에 답하지 못했을 때의 처리를 확인한다.

순위 기준과 물은 지표가 다르면 사전 답을 버리고 답변 불가로 하며, 같으면 사전의 순위 답을 쓴다.
"""

import pytest

from app.services.ask import ask_session
from app.services.calculation import composite


def _scope(q: str):
    return composite.RANKED_SCOPE.search(q)


def test_simple_plan_keeps_the_dictionary_answer() -> None:
    q = "상위 5개 시도의 출생아 수는?"
    trace = {"composite": {"steps": [{"op": "get"}, {"op": "rank", "top": 5}]}}
    assert composite.simple_plan(trace["composite"]["steps"])
    assert not ask_session._ranked_by_other(q, _scope(q), {"indicator": "출생아 수"}, trace)


def test_failed_multi_step_plan_refuses() -> None:
    q = "인구 상위 3개 시도의 고령인구 비율은?"
    steps = [{"op": "get"}, {"op": "rank", "top": 3}, {"op": "get"}, {"op": "pick"}]
    trace = {"composite": {"steps": steps}}
    assert ask_session._ranked_by_other(q, _scope(q), {"indicator": "고령인구 비율"}, trace)


@pytest.mark.needs_data
@pytest.mark.parametrize(
    ("q", "asked", "refuse"),
    [
        ("인구 상위 3개 시도의 고령인구 비율은?", "고령인구 비율", True),
        ("상위 5개 시도의 출생아 수는?", "출생아 수", False),
        ("출생아 수 상위 5개 시도의 출생아 수는?", "출생아 수", False),
    ],
)
def test_without_plan_compares_the_ranking_indicator(q: str, asked: str, refuse: bool) -> None:
    assert ask_session._ranked_by_other(q, _scope(q), {"indicator": asked}, {}) is refuse
