"""답 갈아 끼우기 (_replace_answer): 앞 단계 기록이 사라지지 않고,
차트 · 카드 · 세션은 부르는 곳의 뜻대로"""

import asyncio

import pytest

from app.services.ask import ask_session as s


@pytest.fixture
def cards(monkeypatch):
    called = []

    async def fake(res, asked):
        called.append(asked)
        res["tables"] = {"status": "ok", "recommendations": ["card"]}

    monkeypatch.setattr(s, "_attach_cards", fake)
    monkeypatch.setattr(s.charts, "build", lambda result: {"chart": (result or {}).get("status")})
    return called


def _old():
    return {
        "request_type": "new",
        "status": "unknown_indicator",
        "answer": "처음 답",
        "trace": {
            "hcx_raw": "{...}",
            "understand_ms": 10,
            "replaced": {"by": "tables"},
            "dynamic": ["요청 전체 기록"],
            "answer_judge": {"first": "ok"},
        },
    }


def test_sub_trace_keeps_earlier_records(cards):
    """계산 단계가 표마다 따로 만든 기록(sub)을 들고 와도 질문 해석 · replaced 가 남는다"""
    res = _old()
    sub = {"dynamic": ["이 표 기록"], "compute_ms": 5, "_partial": "칸"}
    new = {"status": "ok", "answer": "새 답", "result": {"status": "ok"}, "trace": sub}
    asyncio.run(s._replace_answer(res, new, "물은 말", sid="sid-1"))
    t = res["trace"]
    assert t["hcx_raw"] == "{...}" and t["understand_ms"] == 10
    assert t["replaced"] == {"by": "tables"}
    # 판단에 읽는 키는 새 답의 것만 (옮기지 않는다)
    assert t["dynamic"] == ["이 표 기록"] and t["_partial"] == "칸" and "answer_judge" not in t
    assert t is sub
    assert res["request_type"] == "new" and res["question"] == "물은 말"
    assert res["search_session"] == "sid-1" and res["answer"] == "새 답"
    assert res["chart"] == {"chart": "ok"} and cards == ["물은 말"]
    assert "status" in res and res["status"] == "ok"


def test_refusal_trace_keeps_earlier_records(cards):
    """답변 불가로 바꿔도(새 {refusal} 기록) 앞 기록이 남는다. 세션 · 차트 · 카드는 넣지 않는다"""
    res = _old()
    new = {"status": "partial_match", "answer": "못 함", "trace": {"refusal": {"to": "x"}}}
    asyncio.run(s._replace_answer(res, new, "처음 말", chart="never", cards="never"))
    t = res["trace"]
    assert t["refusal"] == {"to": "x"} and t["hcx_raw"] == "{...}"
    assert "dynamic" not in t and "answer_judge" not in t
    assert "search_session" not in res and "chart" not in res and cards == []


def test_given_trace_wins(cards):
    """trace 를 주면 그것으로 둔다 (표 목록 답)"""
    res = _old()
    keep = res["trace"]
    new = {"status": "tables", "answer": "표", "trace": {}}
    asyncio.run(s._replace_answer(res, new, "q", chart="never", cards="never", trace=keep))
    assert res["trace"] is keep


@pytest.mark.parametrize("include_trace", [True, False])
def test_empty_or_missing_trace_keeps_only_earlier_diagnostics(cards, include_trace):
    res = _old()
    res["request_type"] = s.CHANGE
    res["trace"]["restate"] = {"asked": "앞 답에 사용한 복원 질문"}
    new = {"status": "ok", "result": {"status": "ok"}}
    if include_trace:
        new["trace"] = {}
    asyncio.run(s._replace_answer(res, new, "q"))
    assert res["trace"] == {"hcx_raw": "{...}", "understand_ms": 10, "replaced": {"by": "tables"}}
    assert not s.judgeable(res)


def test_unless_clarify_and_if_ok(cards):
    res = _old()
    new = {"status": "ok", "clarification": {"q": "?"}, "result": {"status": "ok"}, "trace": {}}
    asyncio.run(s._replace_answer(res, new, "q", chart="unless_clarify", cards="unless_clarify"))
    assert "chart" not in res and cards == []

    res = _old()
    new = {"status": "missing_data", "result": {"status": "missing_data"}, "trace": {}}
    asyncio.run(s._replace_answer(res, new, "q", chart="if_ok", cards="if_ok"))
    assert res["chart"] is None and cards == []


def test_judged_refuse_keeps_earlier_trace(monkeypatch):
    """판정 refuse → 답변 불가 (_judged): 질문은 처음 말, 세션 없음, 앞 기록 · 판정 기록이 남는다"""
    from app.services.observability import flow
    from app.services.review import answer_judge, refusal

    async def verdict(question, parsed, result):
        return {"reason": "통계 질문 아님", "missing": "", "verdict": "refuse"}

    monkeypatch.setattr(answer_judge, "enabled", lambda: True)
    monkeypatch.setattr(answer_judge, "verdict", verdict)
    res = {
        "status": "ok",
        "answer": "서울 인구는 933만 명입니다.",
        "parsed": {"indicator": "총인구", "dynamic_spec": None},
        "result": {"status": "ok", "value": 9330000},
        "sources": [],
        "request_type": s.NEW,
        "question": "서울 인구",
        "trace": {"hcx_raw": "{...}"},
    }
    flow.start()
    asyncio.run(s._judged(res, None, "서울 인구", None))
    assert res["status"] == "out_of_scope" and res["answer"] == refusal.TEMPLATES["out_of_scope"]
    assert res["question"] == "서울 인구" and res["request_type"] == s.NEW
    assert "search_session" not in res and "chart" not in res
    t = res["trace"]
    assert t["hcx_raw"] == "{...}" and t["refusal"]["to"] == "out_of_scope"
    assert t["answer_judge"]["first"]["verdict"] == "refuse"


def test_axis_rank_replaces_with_cards_and_session(monkeypatch, cards):
    """분류 순위 답 (_dynamic_instead): 차트 · 카드 · 세션을 붙이고 앞 기록(axis_rank)이 남는다"""

    async def axis_rank(asked, parsed, trace):
        trace["axis_rank"] = {"tbl_id": "T1"}
        return {
            "status": "ok",
            "answer": "순위",
            "result": {"status": "ok"},
            "trace": {"dynamic": []},
        }

    monkeypatch.setattr(s, "_axis_rank", axis_rank)
    res = {
        "status": "ok",
        "request_type": s.NEW,
        "parsed": {"rank_axis": "연령"},
        "trace": {"hcx_raw": "{...}"},
    }
    state = {"search_session": "S_old"}
    assert asyncio.run(s._dynamic_instead(res, state, "연령별 순위", None)) is True
    assert res["answer"] == "순위" and res["search_session"] == "S_old"
    assert res["question"] == "연령별 순위" and res["request_type"] == s.NEW
    assert res["chart"] == {"chart": "ok"} and cards == ["연령별 순위"]
    assert res["trace"]["hcx_raw"] == "{...}" and res["trace"]["axis_rank"] == {"tbl_id": "T1"}


def test_change_delta():
    assert s._change({"year": 2020}) == {
        "request_type": s.CHANGE,
        "changes": {"year": 2020},
        "chart": None,
        "unclear": None,
    }
