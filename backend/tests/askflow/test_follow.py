"""이어 묻기(follow): Jev 갈래 · LLM 다시 쓰기 · 기록으로 답하기 · 기록 남기기. 모델은 가짜."""

import asyncio

import pytest

from app.askflow import follow, jev
from app.askflow.llm import LLMResult


def _turn(said, status="answered", **kw):
    return {
        "said": said,
        "asked": kw.pop("asked", said),
        "status": status,
        "headline": kw.pop("headline", said),
        **kw,
    }


def _jev(relation, shape="none", conf=0.95, seen=None):
    async def choose(state, questions):
        if seen is not None:
            seen.append((state, questions))
        return (
            {
                "relation": jev.Choice(relation, conf, {relation: conf}),
                "shape": jev.Choice(shape, 1.0, {shape: 1.0}),
            },
            "jev-test",
        )

    return choose


def _llm(*outs, seen=None):
    outs = list(outs)

    async def chat_json(system, user, schema, **kw):
        if seen is not None:
            seen.append(user)
        return LLMResult(outs.pop(0), "qwen-test")

    return chat_json


def _out(relation, question, **kw):
    return {"relation": relation, "question": question, "kept_from_user": [], "reason": "r", **kw}


def test_no_history_means_no_follow():
    assert asyncio.run(follow.decide("서울 인구", None)) is None
    assert asyncio.run(follow.decide("서울 인구", {"turns": []})) is None


def test_jev_relation_then_llm_rewrites(monkeypatch):
    users = []
    monkeypatch.setattr(follow.jev, "choose", _jev("followup"))
    monkeypatch.setattr(
        follow, "chat_json", _llm(_out("followup", "2023년 강원도 혼인 건수는?"), seen=users)
    )
    stored = {"turns": [_turn("2023년 경기도 혼인 건수")]}
    fol = asyncio.run(follow.decide("강원도는?", stored))
    assert (fol.relation, fol.question, fol.by) == ("followup", "2023년 강원도 혼인 건수는?", "jev")
    assert "decided relation: followup" in users[0]


def test_llm_relation_does_not_override_jev(monkeypatch):
    monkeypatch.setattr(follow.jev, "choose", _jev("new"))
    monkeypatch.setattr(follow, "chat_json", _llm(_out("followup", "부산 혼인 건수는?")))
    fol = asyncio.run(follow.decide("부산 혼인 건수는?", {"turns": [_turn("서울 인구")]}))
    assert fol.relation == "new"


def test_jev_failure_falls_back_to_llm_relation(monkeypatch):
    async def broken(state, questions):
        raise jev.JevUnavailable("down")

    monkeypatch.setattr(follow.jev, "choose", broken)
    monkeypatch.setattr(follow, "chat_json", _llm(_out("chart", "", chart="bar")))
    fol = asyncio.run(follow.decide("막대로", {"turns": [_turn("강원 인구 추이")]}))
    assert (fol.relation, fol.chart, fol.by) == ("chart", "bar", "llm")
    assert "jev_error" in fol.trace


def test_empty_rewrite_is_asked_again_with_reason(monkeypatch):
    users = []
    monkeypatch.setattr(follow.jev, "choose", _jev("followup"))
    monkeypatch.setattr(
        follow,
        "chat_json",
        _llm(_out("followup", ""), _out("followup", "대구 출생아 수는?"), seen=users),
    )
    fol = asyncio.run(follow.decide("대구는?", {"turns": [_turn("부산 출생아 수")]}))
    assert fol.question == "대구 출생아 수는?"
    assert "previous output was rejected" in users[1]


def test_rewrite_failing_twice_uses_user_words_and_says_so(monkeypatch):
    monkeypatch.setattr(follow.jev, "choose", _jev("followup"))
    monkeypatch.setattr(follow, "chat_json", _llm(_out("followup", ""), _out("followup", " ")))
    fol = asyncio.run(follow.decide("대구는?", {"turns": [_turn("부산 출생아 수")]}))
    assert (fol.relation, fol.question) == ("new", "대구는?")
    assert follow.LOST_NOTICE in fol.notices


@pytest.mark.parametrize("last_status, offered", [("clarify", True), ("answered", False)])
def test_clarify_reply_offered_only_after_clarify(monkeypatch, last_status, offered):
    seen = []
    monkeypatch.setattr(follow.jev, "choose", _jev("summary", seen=seen))
    asyncio.run(follow.decide("응", {"turns": [_turn("우리 동네 인구", last_status)]}))
    assert ("clarify_reply" in seen[0][1]["relation"]["criteria"]) is offered


def test_history_separates_user_words_from_system_values():
    text = follow.history_text(
        [
            _turn(
                "세종 혼인 건수",
                headline="2025년 9월 세종 혼인 건수는 100건",
                facts=[
                    {
                        "region": "세종특별자치시",
                        "period": "2025년 9월",
                        "label": "혼인 건수",
                        "text": "100건",
                    }
                ],
                tables=["DT_X"],
            ),
            _turn(
                "우리 동네", "clarify", headline="어느 지역인가요?", options=["수원시", "용인시"]
            ),
        ]
    )
    assert "user said: 세종 혼인 건수" in text
    assert (
        "values shown (chosen by the system, not said by the user): 세종특별자치시 · 2025년 9월"
        in text
    )
    assert '[the chatbot asked the user]: "어느 지역인가요?" (options: 수원시 / 용인시)' in text


def test_history_keeps_only_last_ten_turns(monkeypatch):
    seen = []
    monkeypatch.setattr(follow.jev, "choose", _jev("summary", seen=seen))
    turns = [_turn(f"질문{i}") for i in range(12)]
    asyncio.run(follow.decide("정리해줘", {"turns": turns}))
    assert "질문1\n" not in seen[0][0] and "질문2" in seen[0][0] and "질문11" in seen[0][0]


def test_remember_rolls_ten_turns_and_keeps_last_numeric():
    stored = {"turns": [_turn(f"q{i}") for i in range(10)], "last": {"resp": {"answer": "old"}}}
    resp = {
        "status": "clarify",
        "question": "q",
        "answer": "어느?",
        "clarification": {"prompt": "어느?", "options": ["a"]},
    }
    out = follow.remember(stored, "q10", None, None, resp)
    assert len(out["turns"]) == 10 and out["turns"][0]["said"] == "q1"
    assert out["turns"][-1]["options"] == ["a"] and out["turns"][-1]["relation"] == "first"
    assert out["last"] == stored["last"]  # 수치 답이 아니면 직전 수치 답을 그대로 둔다


def test_summary_reply_lists_answered_headlines():
    fol = follow.Follow("summary", "", "정리해줘")
    stored = {
        "turns": [
            _turn("a", headline="서울 인구는 1명"),
            _turn("b", "clarify"),
            _turn("c", headline="부산 인구는 2명"),
        ]
    }
    resp = follow.reply(fol, stored, "sid")
    assert resp["status"] == "answered"
    assert "1. 서울 인구는 1명" in resp["answer"] and "2. 부산 인구는 2명" in resp["answer"]


def test_explain_reply_shows_previous_sources_in_words():
    fol = follow.Follow("explain", "", "어디서 나왔어?")
    last = {
        "resp": {
            "sources": [{"name": "통계청 「인구」 (DT_1)", "basis": "주민등록", "tbl_id": "DT_1"}],
            "basis": {
                "formula": "v1 = value(c1)",
                "metrics": [
                    {"kind": "published", "name": "혼인건수", "note": "신고 기준", "formula": "x"}
                ],
                "assumptions": [{"what": "연도", "chosen": "2023년", "why": "질문에 연도가 있음"}],
            },
            "summary": {"points": ["표의 혼인건수 칸"]},
        }
    }
    resp = follow.reply(fol, {"turns": [_turn("서울 인구")], "last": last}, "sid")
    assert "출처: 통계청 「인구」 (DT_1) (주민등록)" in resp["answer"]
    assert "지표: 혼인건수 (신고 기준)" in resp["answer"]
    assert "가정: 연도: 2023년 (질문에 연도가 있음)" in resp["answer"]
    assert "{" not in resp["answer"] and "value(" not in resp["answer"]
    assert resp["sources"][0]["tbl_id"] == "DT_1"
    assert resp["summary"]["points"] == ["표의 혼인건수 칸"]


def test_chart_of_single_value_says_why():
    fol = follow.Follow("chart", "", "막대로", chart="bar")
    last = {
        "shown": [{"from": "v1", "cells": [{"value": 5494}]}],
        "chart_want": None,
        "resp": {"status": "answered", "answer": "강원 혼인 5,494건"},
    }
    resp = follow.reply(fol, {"turns": [_turn("강원 혼인")], "last": last}, "sid")
    assert resp["answer"].startswith("직전 답은 값이 하나라")


def test_chart_without_previous_numbers_asks_back():
    fol = follow.Follow("chart", "", "막대로", chart="bar")
    resp = follow.reply(fol, {"turns": [_turn("서울 인구", "clarify")]}, "sid")
    assert resp["status"] == "clarify" and resp["clarification"]["kind"] == "route"


def test_chart_shape_it_cannot_draw_keeps_previous_answer(monkeypatch):
    monkeypatch.setattr(follow.respond, "_chart", lambda shown, want: None)
    fol = follow.Follow("chart", "", "선으로", chart="line")
    last = {
        "shown": [],
        "resp": {"status": "answered", "answer": "서울 인구는 1명", "chart": {"type": "bar"}},
    }
    resp = follow.reply(fol, {"turns": [_turn("서울 인구")], "last": last}, "sid")
    assert resp["chart"] == {"type": "bar"} and "그릴 수 없" in resp["answer"]
    assert not resp["notice"]


def test_jev_needs_key(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    with pytest.raises(jev.JevUnavailable):
        asyncio.run(jev.choose("s", {"q": {"instructions": "i", "criteria": {"a": "a"}}}))


# ── 구조 C: 앞 턴 표를 표 고르기에 참고로 ─────────────────────────────


def test_context_uses_referred_turns_then_latest_answer():
    turns = [
        _turn("충남 인구", tables=["DT_A"]),
        _turn("충북 인구", tables=["DT_B"]),
        _turn("우리 동네", "clarify"),
    ]
    fol = follow.Follow("followup", "충남 충북 비교", "둘 비교", refers_to=[1, 2])
    assert follow.context(fol, {"turns": turns}) == {
        "prev_tables": [
            {"tbl_id": "DT_A", "asked": "충남 인구"},
            {"tbl_id": "DT_B", "asked": "충북 인구"},
        ]
    }
    fol.refers_to = []
    assert follow.context(fol, {"turns": turns})["prev_tables"] == [
        {"tbl_id": "DT_B", "asked": "충북 인구"}
    ]
    assert follow.context(fol, {"turns": [_turn("q", "clarify")]}) is None


def test_pick_sees_previous_table_but_llm_chooses(monkeypatch):
    from app.askflow.nodes import pick as pick_node

    users = []

    async def chat_json(system, user, schema, **kw):
        users.append(user)
        return LLMResult({"pick": "1", "why": "w"}, "m")

    monkeypatch.setattr(pick_node, "chat_json", chat_json)
    monkeypatch.setattr(pick_node.tables, "describe", lambda t: f"표 {t}")
    state = {
        "route": {"question_full": "충북 인구는?", "route": "numeric"},
        "search": {"candidates": [{"tbl_id": "DT_NEW"}]},
        "context": {"prev_tables": [{"tbl_id": "DT_OLD", "asked": "충남 인구는?"}]},
    }
    out = asyncio.run(pick_node.pick(state))
    assert "앞 대화에서 쓴 표: 후보 2 (그때 질문: 충남 인구는?)" in users[0]
    assert "[후보 2] DT_OLD" in users[0]
    assert out["pick"]["tbl_id"] == "DT_NEW"  # LLM 이 고른 것을 그대로 (코드가 앞 표로 바꾸지 않음)


def test_pick_without_context_is_unchanged(monkeypatch):
    from app.askflow.nodes import pick as pick_node

    users = []

    async def chat_json(system, user, schema, **kw):
        users.append(user)
        return LLMResult({"pick": "1", "why": "w"}, "m")

    monkeypatch.setattr(pick_node, "chat_json", chat_json)
    monkeypatch.setattr(pick_node.tables, "describe", lambda t: f"표 {t}")
    state = {
        "route": {"question_full": "q", "route": "numeric"},
        "search": {"candidates": [{"tbl_id": "DT_1"}]},
    }
    asyncio.run(pick_node.pick(state))
    assert users[0].startswith("질문: q\n\n[후보 1] DT_1")


def _jev_intents(relation, recompute, explain):
    async def choose(state, questions):
        assert {"recompute", "explain"} <= set(questions)
        yn = lambda v: jev.Choice("yes" if v else "no", 0.9, {})  # noqa: E731
        return (
            {
                "relation": jev.Choice(relation, 0.84, {}),
                "shape": jev.Choice("none", 1.0, {}),
                "recompute": yn(recompute),
                "explain": yn(explain),
            },
            "jev-test",
        )

    return choose


LAST = {
    "resp": {
        "basis": {
            "assumptions": [{"what": "어린이 연령", "chosen": "0~17세", "why": "아동복지법"}],
            "metrics": [],
        }
    }
}


def test_explain_plus_recompute_becomes_followup_with_lead(monkeypatch):
    """설명을 묻는 모양이지만 다른 조건으로 다시 계산해 달라는 말 (12/07)"""
    monkeypatch.setattr(follow.jev, "choose", _jev_intents("explain", True, True))
    monkeypatch.setattr(follow, "chat_json", _llm(_out("followup", "춘천 0~14세 인구 변화는?")))
    stored = {"turns": [_turn("춘천 아이들 얼마나 줄었어?")], "last": LAST}
    fol = asyncio.run(follow.decide("그 나이가 어린이야? 다른 범위로", stored))
    assert fol.relation == "followup" and fol.question == "춘천 0~14세 인구 변화는?"
    assert "0~17세" in fol.explain_lead and "explain + 다시 계산" in fol.trace["combined"]
    state = follow.mark({"answer": {"text": "값입니다."}, "trace": []}, fol)
    assert state["answer"]["text"].startswith("앞 답은 이렇게 보았습니다: 어린이 연령: 0~17세")
    assert state["answer"]["text"].endswith("값입니다.")


def test_explain_only_stays_explain(monkeypatch):
    monkeypatch.setattr(follow.jev, "choose", _jev_intents("explain", False, True))
    stored = {"turns": [_turn("춘천 아이들 얼마나 줄었어?")], "last": LAST}
    fol = asyncio.run(follow.decide("어느 표에서 가져왔어?", stored))
    assert fol.relation == "explain" and fol.explain_lead is None


def test_followup_without_explain_has_no_lead(monkeypatch):
    monkeypatch.setattr(follow.jev, "choose", _jev_intents("followup", True, False))
    monkeypatch.setattr(follow, "chat_json", _llm(_out("followup", "부산 인구 변화는?")))
    stored = {"turns": [_turn("춘천 인구 변화")], "last": LAST}
    fol = asyncio.run(follow.decide("부산은?", stored))
    assert fol.relation == "followup" and fol.explain_lead is None


def test_previous_conditions_reach_the_plan(monkeypatch):
    """같은 대화에서 정한 연령 정의는 지역만 바꾼 턴의 계획에도 넘어간다 (12/07)"""
    state = {
        "plan": {
            "values": [{"id": "kids", "measure": "어린이 인구", "region": {"names": ["춘천시"]},
                        "period": {"kind": "last_n_years", "n": 5},
                        "breakdown": {"sex": "계", "age": {"from": 0, "to": 13}}}],
            "assumptions": [{"what": "어린이", "chosen": "0~13세", "why": "질문 기준"}],
        },
        "facts": {"shown": []},
        "answer": {},
    }  # fmt: skip
    resp = {"status": "answered", "answer": "줄었습니다.", "sources": [{"tbl_id": "T1"}]}
    mem = follow.remember(None, "춘천 어린이 인구 변화", None, state, resp)
    turn = mem["turns"][-1]
    assert turn["conditions"]["values"][0]["breakdown"]["age"] == {"from": 0, "to": 13}
    fol = follow.Follow(relation="followup", question="원주 어린이 인구 변화는?", said="원주였어")
    ctx = follow.context(fol, mem)
    assert ctx["prev_tables"][0]["tbl_id"] == "T1"
    assert ctx["prev_conditions"][0]["assumptions"] == ["어린이: 0~13세 (질문 기준)"]
