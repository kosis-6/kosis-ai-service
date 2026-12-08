"""'이렇게 구했어요': 답에 쓴 조회만 요약에, 헛돈 조회는 접어 둔다 (12/08)"""

from app.agent import integrated


def _lookup(oid: str, *texts: str) -> dict:
    return {
        "id": oid,
        "tool": "query_statistics",
        "results": [{"cells": [{"ref": f"{oid}#{i}", "text": t} for i, t in enumerate(texts)]}],
    }


ITEMS = [{"id": i, "kind": "lookup"} for i in ("S1", "S2", "S3")]


def test_lookup_used_when_its_numbers_are_in_answer():
    obs = [
        _lookup("S1", "10,613명", "17,841명"),
        _lookup("S2", "38,276명"),
        _lookup("S3", "63,394명"),
    ]
    got = integrated._mark_used(
        ITEMS, obs, "영통구가 38,276명, 권선구가 63,394명으로 가장 많습니다."
    )
    assert [p["used"] for p in got] == [False, True, True]


def test_chart_and_combine_inputs_count_as_used():
    obs = [
        _lookup("S1", "1,234명"),
        _lookup("S2", "5,678명"),
        _lookup("S3", "9,999명"),
        {"id": "C1", "tool": "make_chart", "used_sources": ["S1"]},
        {"id": "C2", "tool": "combine", "calculation": {"inputs": {"S2#0": {}}}},
    ]
    got = integrated._mark_used(ITEMS, obs, "그래프로 보여 드립니다.")
    assert [p["used"] for p in got] == [True, True, False]


def test_nothing_folded_when_no_number_matches():
    """반올림해 쓴 답 등 아무 조회도 맞지 않으면 접지 않는다"""
    obs = [_lookup("S1", "38,276명"), _lookup("S2", "63,394명"), _lookup("S3", "7명")]
    got = integrated._mark_used(ITEMS, obs, "약 3만 8천 명입니다.")
    assert all("used" not in p for p in got)


def test_single_digit_numbers_do_not_mark_used():
    obs = [_lookup("S1", "3위"), _lookup("S2", "12,345명"), _lookup("S3", "6만")]
    got = integrated._mark_used(ITEMS, obs, "3개 구 중 12,345명이 가장 많습니다.")
    assert [p["used"] for p in got] == [False, True, False]


def test_chat_writes_with_qwen_first(monkeypatch):
    """잡담은 Qwen 이 먼저 쓴다 (12/08). Sonnet 은 부르지 않는다"""
    import asyncio

    from app.askflow import llm

    async def qwen(system, user, schema, **kw):
        return llm.LLMResult({"answer": "안녕하세요!"}, "qwen", [])

    async def sonnet(*a, **kw):
        raise AssertionError("잡담에 Sonnet 을 부름")

    monkeypatch.setattr(integrated.llm, "chat_json", qwen)
    monkeypatch.setattr(integrated.llm, "_call_claude", sonnet)
    monkeypatch.setattr(integrated.llm, "_claude_ready", lambda: True)
    monkeypatch.setattr(integrated.prompt, "writer_system", lambda: "s")
    answer, model = asyncio.run(integrated._write("안녕", qwen_first=True))
    assert answer == "안녕하세요!" and model == "qwen (잡담)"
