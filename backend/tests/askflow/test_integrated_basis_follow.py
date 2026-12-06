"""기준 묶음이 정하지 못해도 엔진보다 먼저 되묻지 않는다 (세진 12/07)"""

import asyncio

import pytest

from app.agent import basis, integrated, router

GROUP = {"id": "population", "name": "인구", "ask": "어느 기준?", "options": []}
ANSWERED_TURN = {
    "user": "춘천시 어린이 인구 변화량은?",
    "answer": "…",
    "asked": False,
    "evidence": [
        {"id": "S1", "input": "춘천시 어린이 인구", "status": "answered", "tables": ["DT_1B04006"]}
    ],
}


@pytest.fixture
def run(monkeypatch):
    seen = {}

    def go(history, relation):
        async def choose_route(question, hist):
            return router.Route(route="numeric", relation=relation, by="jev")

        async def choose_basis(text):
            return basis.Pick(group=GROUP, clarify=True, trace={"option_confidence": 0.44})

        async def answer(sid, question, route, pick, state, screen, start, hint=None):
            seen["pick"] = pick
            return {"session_id": sid}, {"user": question, "evidence": []}

        monkeypatch.setattr(integrated.router, "choose", choose_route)
        monkeypatch.setattr(integrated.basis, "choose", choose_basis)
        monkeypatch.setattr(integrated, "_answer", answer)
        sid, state = integrated._session(None)  # noqa: SLF001
        state["history"] = list(history)
        asyncio.run(integrated.handle(sid, "원주는?"))
        integrated._sessions.pop(sid, None)  # noqa: SLF001
        return seen["pick"]

    return go


def test_followup_with_previous_table_does_not_ask(run):
    pick = run([ANSWERED_TURN], "followup")
    assert not pick.clarify
    assert pick.option is None and pick.fixed_text() is None
    assert pick.trace["kept_prev_table"] is True


def test_new_question_does_not_ask_before_engine(run):
    """12/07: 새 질문도 기준을 못 정했다고 엔진보다 먼저 되묻지 않는다"""
    pick = run([ANSWERED_TURN], "new")
    assert not pick.clarify and pick.fixed_text() is None
    assert pick.trace["deferred_clarify"] is True and pick.trace["kept_prev_table"] is False


def test_followup_without_answered_table_does_not_ask_either(run):
    turn = {**ANSWERED_TURN, "evidence": [{**ANSWERED_TURN["evidence"][0], "status": "failed"}]}
    pick = run([turn], "followup")
    assert not pick.clarify and pick.trace["kept_prev_table"] is False
