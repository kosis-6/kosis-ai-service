"""계획 다시가 '만들 수 없는 값'이라 해도, 같은 질문의 통계표 찾기가 이미 '제공 범위 밖'이면
그 사유로 끝낸다 (11/29 로컬 점검: '외국인 근로자 임금 통계 어디서 봐?')"""

import asyncio

import pytest

from app.agent import replan
from app.services.ask import ask_session
from app.services.review import refusal

OUTSIDE = "제공 범위(KOSIS 인구 분야 통계표)에서 질문에 맞는 통계표를 찾지 못했습니다."


def _run(monkeypatch, found):
    async def call(asked, first, verdict, parsed, tried, record):
        return {"combine": {"op": replan.NOT_COMPUTABLE}, "changed": "임금은 만들 수 없음"}

    monkeypatch.setattr(replan, "call", call)
    monkeypatch.setattr(replan, "first_plan_of", lambda found, parsed: {})
    token = ask_session._found_now.set(found)
    try:
        res = {"status": "ok", "parsed": {"indicator": "외국인근로자 수"}, "sources": []}
        return asyncio.run(ask_session._replan_compute(res, {}, "외국인 근로자 임금", None))
    finally:
        ask_session._found_now.reset(token)


def test_search_out_of_scope_wins_over_not_computable(monkeypatch) -> None:
    again, how = _run(monkeypatch, {"status": "out_of_scope", "answer": OUTSIDE})
    assert how == "계획 다시"
    assert again["status"] == "out_of_scope" and again["answer"] == OUTSIDE
    assert "평균연령" not in again["answer"]
    assert again["status"] in ask_session.REFUSAL_ENDS  # 고리가 판정 없이 이 사유로 끝낸다


@pytest.mark.parametrize("found", [None, {"status": "ok", "answer": "표 안내"}])
def test_not_computable_stays_when_search_did_not_say_out_of_scope(monkeypatch, found) -> None:
    again, _ = _run(monkeypatch, found)
    assert again["status"] == replan.REFUSAL_CODE
    assert again["answer"] == refusal.TEMPLATES[replan.REFUSAL_CODE]
