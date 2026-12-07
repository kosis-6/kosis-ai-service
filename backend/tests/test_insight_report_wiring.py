"""통합판 답 → 보고서 담기 · 인사이트 보고서 연결 (integrated_screen · reports)"""

import asyncio

from app.agent import integrated_screen
from app.services import insight_report
from app.services.reporting import reports


def _lookup(lid, rows):
    return {
        "id": lid,
        "input": "마포구 1인가구 수 추이",
        "restated": "마포구 1인가구 수 2020~2024년",
        "results": [
            {
                "label": "마포구 1인가구 수",
                "unit": "가구",
                "cells": [
                    {"ref": f"{lid}#{i}", "where": f"마포구 {p}", "text": f"{v:,}가구",
                     "value": v, "period": p, "region": "마포구", "label": "계"}
                    for i, (p, v) in enumerate(rows, 1)
                ],
            }
        ],
        "sources": ["통계청 「인구총조사」 (DT_X)"],
    }  # fmt: skip


def test_report_data_only_for_numeric_answers():
    lk = _lookup("S2", [("2020", 70000), ("2024", 82000)])
    got = {"lookups": [lk]}
    ok = integrated_screen._report_data("ok", got)
    assert ok["reportable"] is True
    assert ok["report_data"] == {"kind": "integrated", "lookups": [lk]}
    assert integrated_screen._report_data("clarify", got)["reportable"] is False
    assert integrated_screen._report_data("ok", {"lookups": []})["reportable"] is False


def test_insight_content_reids_lookups_per_answer(monkeypatch):
    seen = {}

    async def fake_write(lookups, questions, request, previous):
        seen.update(lookups=lookups, questions=questions, request=request, previous=previous)
        return {"kind": "insight"}

    monkeypatch.setattr(insight_report, "write", fake_write)
    same_id = _lookup("S2", [("2020", 70000), ("2024", 82000)])
    report = {
        "purpose": "마포구 1인가구 변화",
        "items": [
            {"snapshot": {"question": "첫 질문", "report_data": {"lookups": [same_id]}}},
            {"snapshot": {"question": "둘째 질문", "report_data": {"lookups": [same_id]}}},
        ],
    }
    asyncio.run(reports._insight_content(report))
    assert [lk["id"] for lk in seen["lookups"]] == ["q1.S2", "q2.S2"]
    assert seen["lookups"][1]["results"][0]["cells"][0]["ref"] == "q2.S2#1"
    assert seen["questions"] == ["첫 질문", "둘째 질문"]
    assert seen["request"] == "마포구 1인가구 변화" and seen["previous"] is None


def test_revise_passes_previous_report_and_request(monkeypatch):
    """만든 보고서를 고쳐 달라는 말: 앞 보고서와 그 말을 함께 넘긴다 (줄이기도 같은 길)"""
    seen = {}

    async def fake_write(lookups, questions, request, previous):
        seen.update(request=request, previous=previous)
        return {"kind": "insight"}

    monkeypatch.setattr(insight_report, "write", fake_write)
    old = {"kind": "insight", "blocks": [{"type": "text", "text": "앞 보고서", "refs": []}]}
    lk = _lookup("S2", [("2020", 70000), ("2024", 82000)])
    report = {
        "purpose": None,
        "status": "ready",
        "content": old,
        "items": [{"snapshot": {"question": "q", "report_data": {"lookups": [lk]}}}],
    }
    asyncio.run(reports._insight_content(report, "2번 인사이트 빼줘"))
    assert seen == {"request": "2번 인사이트 빼줘", "previous": old}
    asyncio.run(reports._insight_content(report, None, shorten=True))
    assert seen["request"] == "더 짧게 줄여 주세요"


CANDS = {
    "i1": {"kind": "change", "statement": "A는 10명에서 20명으로 늘었습니다.", "refs": ["S1#1"]},
    "i2": {"kind": "gap", "statement": "B가 C보다 5명 많습니다.", "refs": ["S1#2"]},
}


def _out(**over):
    base = {
        "title": "t",
        "blocks": [
            {"type": "text", "text": "요약입니다.", "refs": ["i1"]},
            {"type": "insight", "id": "i1", "headline": "A가 늘었습니다"},
        ],
        "missing": [],
    }
    return insight_report.shape(base | over)


def test_check_accepts_free_layout():
    assert insight_report.check(_out(), CANDS, "") == []
    listed = _out(
        blocks=[
            {"type": "heading", "text": "결론"},
            {"type": "list", "items": [{"text": "B가 더 많습니다.", "refs": ["i2"]}]},
            {"type": "insight", "id": "i2", "headline": "B가 C를 앞섭니다"},
        ]
    )
    assert insight_report.check(listed, CANDS, "") == []


def test_check_rejects_numbers_banned_words_and_bad_refs():
    out = _out(
        blocks=[
            {"type": "text", "text": "20명으로 늘어난 영향입니다.", "refs": ["i2"]},
            {"type": "insight", "id": "i1", "headline": ""},
        ]
    )
    problems = " ".join(insight_report.check(out, CANDS, "1인가구"))
    assert "숫자" in problems and "영향" in problems and "i2" in problems and "headline" in problems
    assert insight_report.check(_out(blocks=[]), CANDS, "")  # 인사이트가 하나도 없음
    dup = _out(blocks=[{"type": "insight", "id": "i1", "headline": "x"}] * 2)
    assert any("두 번" in p for p in insight_report.check(dup, CANDS, ""))


def test_user_title_with_banned_word_is_not_checked():
    out = _out(title="카페 창업이 필요한지 판단의 근거")
    assert insight_report.check(out, CANDS, "", "카페 창업이 필요한지 판단의 근거") == []
    assert insight_report.check(out, CANDS, "", "")


def test_malformed_llm_output_is_shaped_not_crashing():
    out = insight_report.shape(
        {
            "blocks": [
                {"type": "insight", "id": "i1"},
                "x",
                {"type": "pic"},
                {"type": "list", "items": ["한 줄", 3]},
            ],
            "missing": "x",
        }
    )
    assert out["blocks"] == [
        {"type": "insight", "id": "i1", "headline": ""},
        {"type": "list", "items": [{"text": "한 줄", "refs": []}]},
    ]
    assert out["missing"] == []
    problems = insight_report.check(out, CANDS, "")
    assert any("title" in p for p in problems)


def test_numbers_match_whole_not_substring():
    out = _out(
        blocks=[
            {"type": "text", "text": "202년 기준입니다.", "refs": []},
            {"type": "insight", "id": "i1", "headline": "x"},
        ]
    )
    assert insight_report.check(out, CANDS, "2023년 서울 인구")
    ok = _out(
        blocks=[
            {"type": "text", "text": "2023년 기준입니다.", "refs": []},
            {"type": "insight", "id": "i1", "headline": "x"},
        ]
    )
    assert insight_report.check(ok, CANDS, "2023년 서울 인구") == []


def _two_lookups():
    return [
        _lookup("S1", [("2020", 70000), ("2024", 82000)]),
        {
            **_lookup("S2", [("2020", 372000), ("2024", 359000)]),
            "results": [
                {
                    "label": "마포구 총인구",
                    "unit": "명",
                    "cells": [
                        {
                            "ref": f"S2#{i}",
                            "where": f"마포구 {p}",
                            "text": f"{v:,}명",
                            "value": v,
                            "period": p,
                            "region": "마포구",
                            "label": "계",
                        }
                        for i, (p, v) in enumerate([("2020", 372000), ("2024", 359000)], 1)
                    ],
                }
            ],
        },
    ]


def test_write_attaches_evidence_under_headline(monkeypatch):
    """LLM 은 뜻(headline)만, 숫자 근거(statement)는 코드가 붙인다. 질문 문구는 싣지 않는다"""

    async def fake_ask(system, user):
        import json

        cands = json.loads(user)["candidates"]
        first = cands[0]["id"]
        return {
            "title": "마포구 가구와 인구",
            "blocks": [
                {"type": "text", "text": "인구와 1인가구가 다르게 움직였습니다.", "refs": [first]},
                {"type": "insight", "id": first, "headline": "인구가 줄어도 1인가구는 늘었습니다"},
            ],
            "missing": ["주택 수"],
        }, "test"

    monkeypatch.setattr(insight_report, "_ask", fake_ask)
    c = asyncio.run(insight_report.write(_two_lookups(), ["마포구 1인가구 수 추이"]))
    ins = [b for b in c["blocks"] if b["type"] == "insight"]
    assert ins[0]["n"] == 1 and ins[0]["headline"].startswith("인구가 줄어도")
    assert "+17.1%" in ins[0]["statement"]
    assert c["summary"] == [{"text": "인구와 1인가구가 다르게 움직였습니다."}]
    assert "questions" not in c and all("question" not in d for d in c["data"])
    assert c["generated_by"] == "test" and c["warnings"] == []


def test_write_falls_back_to_previous_report_when_revision_fails(monkeypatch):
    async def bad_ask(system, user):
        return {"title": "", "blocks": []}, "test"

    monkeypatch.setattr(insight_report, "_ask", bad_ask)
    first = asyncio.run(insight_report.write(_two_lookups(), []))  # 처음부터 실패: 점수 순
    assert first["generated_by"] == "fallback" and first["insights"]
    prev = {**first, "title": "앞 제목"}
    again = asyncio.run(insight_report.write(_two_lookups(), [], "결론부터", prev))
    assert again["title"] == "앞 제목"  # 고치기에 실패하면 앞 보고서를 그대로 둔다
    assert [i["id"] for i in again["insights"]] == [i["id"] for i in first["insights"]]


def test_report_text_for_insight_content():
    from app.services.ask import ask_session

    text = ask_session.report_text(
        {
            "kind": "insight",
            "title": "주제",
            "blocks": [
                {"type": "text", "text": "요약 문장"},
                {"type": "insight", "n": 1, "headline": "A가 늘었습니다", "statement": "A 10→20"},
            ],
            "limits": ["한계"],
        }
    )
    assert text.startswith("주제") and "요약 문장" in text
    assert "1. A가 늘었습니다" in text and "근거: A 10→20" in text


def test_agent_sees_values_of_integrated_answers():
    from app.agent.report import report_tool_context

    lk = _lookup("S2", [("2020", 70000), ("2024", 82000)])
    resp = {"question": "q", "reportable": True, "report_data": {"lookups": [lk]}}
    row = report_tool_context._turn_row({"id": 7, "question": "q", "response": resp})
    assert row["label"] == "마포구 1인가구 수"
    assert row["value"] == "마포구 2024 82,000가구"
    assert row["values"] == "마포구 2020 70,000가구 · 마포구 2024 82,000가구"


def test_report_view_lists_insights_by_number():
    from app.agent import report_tools

    report = {
        "id": 1,
        "title": "t",
        "status": "ready",
        "items": [],
        "content": {"kind": "insight", "insights": [{"n": 1, "headline": "뜻", "statement": "s"}]},
    }
    view = report_tools.report_view(report)
    assert view["kind"] == "insight" and view["insights"] == [{"n": 1, "headline": "뜻"}]
