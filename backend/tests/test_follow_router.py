"""이어 묻기 라우터 (FOLLOW_ROUTER): 대화 기록으로 새 말을 가르고 완전한 질문으로 다시 쓴다"""

import asyncio

import pytest

from app.services import ask_session as s

STATE = {
    "conditions": {"type": "value", "indicator": "출생아 수", "regions": ["부산"], "year": 2024},
    "sources": {},
    "last": {"answer": "2024년 부산광역시의 출생아 수는 1명입니다.", "status": "ok", "chart": None},
    "history": ["2024년 부산광역시의 출생아 수는 1명입니다."],
    "talk": [{"q": "2024년 부산 출생아 수", "a": "2024년 부산광역시의 출생아 수는 1명입니다."}],
}


@pytest.fixture(autouse=True)
def router_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s.get_settings(), "follow_router", True)


def test_parse_route_reads_relation_and_question() -> None:
    assert s.parse_route('{"relation": "followup", "question": " 2024년  울산 출생아 수 "}') == {
        "relation": "followup",
        "question": "2024년 울산 출생아 수",
    }
    assert s.parse_route("모르겠음") == {"relation": "", "question": ""}
    assert s.parse_route('{"relation": "other", "question": "x"}')["relation"] == ""


def test_talk_history_numbers_turns() -> None:
    text = s.talk_history(STATE)
    assert text.startswith("1. 사용자: 2024년 부산 출생아 수")
    assert "챗봇: 2024년 부산광역시의 출생아 수는 1명입니다." in text


def test_wants_router_needs_setting_talk_and_no_dedicated_pending(monkeypatch) -> None:
    assert s.wants_router(STATE, None)
    assert not s.wants_router({**STATE, "talk": []}, None)
    assert not s.wants_router(None, None)
    assert not s.wants_router(STATE, {"clarification_kind": "x"})
    assert not s.wants_router({**STATE, "pending": {"missing": "year"}}, None)
    monkeypatch.setattr(s.get_settings(), "follow_router", False)
    assert not s.wants_router(STATE, None)


def test_followup_goes_to_new_question_path_with_rewritten_sentence(monkeypatch) -> None:
    seen: dict = {}

    async def chat(prompt, system):
        seen["system"] = system
        return '{"relation": "followup", "question": "2024년 울산 출생아 수는?"}'

    async def turn(state, question, selections=None, user_id=None):
        seen["turn"] = (state, question)
        return {"status": "ok", "answer": "답", "trace": {}}, {}, None

    monkeypatch.setattr(s, "_follow_chat", chat)
    monkeypatch.setattr(s, "_turn", turn)
    res, _, _ = asyncio.run(s._routed(STATE, "울산은?", None))
    assert seen["turn"] == (None, "2024년 울산 출생아 수는?")  # 앞 대화 없이 새 질문 경로
    assert "1. 사용자: 2024년 부산 출생아 수" in seen["system"]
    assert res["request_type"] == s.CHANGE
    assert res["question"] == res["routed_question"] == "2024년 울산 출생아 수는?"
    assert res["trace"]["router"]["asked"] == "울산은?"


@pytest.mark.parametrize("raw", ["", "아무 말", '{"relation": "unclear", "question": ""}'])
def test_unreadable_or_unclear_goes_back_to_existing_path(monkeypatch, raw) -> None:
    async def chat(prompt, system):
        return raw

    monkeypatch.setattr(s, "_follow_chat", chat)
    assert asyncio.run(s._routed(STATE, "그건?", None)) is None


def test_call_failure_goes_back_to_existing_path(monkeypatch) -> None:
    async def chat(prompt, system):
        raise RuntimeError("down")

    monkeypatch.setattr(s, "_follow_chat", chat)
    assert asyncio.run(s._routed(STATE, "울산은?", None)) is None


def test_summary_of_one_answer_reuses_last_answer(monkeypatch) -> None:
    async def chat(prompt, system):
        return '{"relation": "summary", "question": ""}'

    monkeypatch.setattr(s, "_follow_chat", chat)
    res, _, _ = asyncio.run(s._routed(STATE, "요약해 줘", None))
    assert res["request_type"] == s.SUMMARY


def test_chart_without_readable_shape_goes_back_to_existing_path(monkeypatch) -> None:
    async def chat(prompt, system):
        return '{"relation": "chart", "question": ""}'

    monkeypatch.setattr(s, "_follow_chat", chat)
    monkeypatch.setattr(s, "chart_request", lambda q: None)
    assert asyncio.run(s._routed(STATE, "다르게 보여 줘", None)) is None


def test_explain_shows_basis_lines_of_last_answer(monkeypatch) -> None:
    async def chat(prompt, system):
        return '{"relation": "explain", "question": ""}'

    last = {
        **STATE["last"],
        "answer": "값은 20.03%입니다.\n\n- 계산: A 1명 ÷ B 5명 × 100 = 20%\n※ 설명 줄\n출처: 표",
    }
    monkeypatch.setattr(s, "_follow_chat", chat)
    res, _, _ = asyncio.run(s._routed({**STATE, "last": last}, "어떻게 계산했어?", None))
    assert res["request_type"] == s.SOURCE
    assert res["answer"].split("\n")[1:] == [
        "- 계산: A 1명 ÷ B 5명 × 100 = 20%",
        "※ 설명 줄",
        "출처: 표",
    ]


def test_explain_without_basis_lines_goes_back_to_existing_path(monkeypatch) -> None:
    async def chat(prompt, system):
        return '{"relation": "explain", "question": ""}'

    monkeypatch.setattr(s, "_follow_chat", chat)
    assert asyncio.run(s._routed(STATE, "그건 뭐야?", None)) is None


def test_refused_rewrite_falls_back_to_users_words(monkeypatch) -> None:
    async def chat(prompt, system):
        return '{"relation": "followup", "question": "다시 쓴 문장"}'

    async def turn(state, question, selections=None, user_id=None):
        return {"status": "out_of_scope", "answer": "범위 밖", "trace": {}}, {}, None

    monkeypatch.setattr(s, "_follow_chat", chat)
    monkeypatch.setattr(s, "_turn", turn)
    assert asyncio.run(s._routed(STATE, "거기는?", None)) is None
