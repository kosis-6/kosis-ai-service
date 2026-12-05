import asyncio

import pytest

from app.askflow import graph, llm
from app.askflow.nodes import route as route_node
from app.askflow.nodes import search as search_node


async def no_tables(state):
    return {"search": {"candidates": []}}


def fake_llm(outputs):
    calls = []

    async def chat_json(system, user, schema, **kw):
        calls.append({"system": system, "user": user})
        return llm.LLMResult(outputs.pop(0), "fake", [])

    return chat_json, calls


def test_route_numeric(monkeypatch):
    fn, calls = fake_llm([{"route": "numeric", "reason": "r", "ask": "", "missing": []}])
    monkeypatch.setattr(route_node, "chat_json", fn)
    monkeypatch.setattr(search_node, "search", no_tables)
    out = asyncio.run(graph.run("서울 출생아 수"))
    assert out["route"]["route"] == "numeric"
    assert out["route"]["question_full"] == "서울 출생아 수"
    assert calls[0]["user"] == "서울 출생아 수"


def test_follow_merges_pending_answer(monkeypatch):
    fn, calls = fake_llm(
        [{"route": "numeric", "question_full": "대구 수성구 노인 몇 명?", "reason": "r"}]
    )
    monkeypatch.setattr(route_node, "chat_json", fn)
    monkeypatch.setattr(search_node, "search", no_tables)
    pending = {"question": "우리 동네 노인 몇 명?", "ask": "어느 지역인가요?"}
    out = asyncio.run(graph.run("대구 수성구", pending=pending))
    assert out["route"]["question_full"] == "대구 수성구 노인 몇 명?"
    assert "원래 질문: 우리 동네 노인 몇 명?" in calls[0]["user"]


@pytest.mark.parametrize("r", ["clarify", "refuse_causal", "refuse_not_stats"])
def test_non_numeric_routes_end(monkeypatch, r):
    fn, _ = fake_llm([{"route": r, "reason": "r", "ask": "어디?", "missing": ["region"]}])
    monkeypatch.setattr(route_node, "chat_json", fn)
    out = asyncio.run(graph.run("q"))
    assert out["route"]["route"] == r and "search" not in out


def test_fallback_notice_kept(monkeypatch):
    async def chat_json(system, user, schema, **kw):
        return llm.LLMResult(
            {"route": "numeric", "reason": "r", "ask": "", "missing": []},
            "HCX-007",
            [llm.FALLBACK_NOTICE],
        )

    monkeypatch.setattr(route_node, "chat_json", chat_json)
    monkeypatch.setattr(search_node, "search", no_tables)
    out = asyncio.run(graph.run("q"))
    assert out["notices"] == [llm.FALLBACK_NOTICE]


def test_parse_json_rejects_non_json():
    with pytest.raises(llm.LLMBadOutput):
        llm.parse_json("route: numeric")


def test_bad_output_retried_once_with_penalty(monkeypatch):
    seen = []

    async def call(messages, schema, effort, max_tokens, repetition_penalty=None):
        seen.append(repetition_penalty)
        return ('{"pick": "2", "why": "enalenalenal' if len(seen) == 1 else '{"pick": "2"}'), "m"

    monkeypatch.setattr(llm, "_call_primary", call)
    out = asyncio.run(llm.chat_json("s", "u", {}))
    assert out.data == {"pick": "2"} and seen == [None, llm.REPEAT_PENALTY]


def test_bad_output_twice_raises(monkeypatch):
    async def call(messages, schema, effort, max_tokens, repetition_penalty=None):
        return "not json", "m"

    monkeypatch.setattr(llm, "_call_primary", call)
    with pytest.raises(llm.LLMBadOutput):
        asyncio.run(llm.chat_json("s", "u", {}))
