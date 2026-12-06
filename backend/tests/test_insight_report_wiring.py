"""통합판 답 → 보고서 담기 · 인사이트 보고서 연결 (integrated_screen · reports)"""

import asyncio

from app.agent import integrated_screen
from app.services import insight_report, reports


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

    async def fake_write(lookups, questions, topic):
        seen.update(lookups=lookups, questions=questions, topic=topic)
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
    assert seen["topic"] == "마포구 1인가구 변화"


def test_check_rejects_numbers_and_banned_words():
    cands = {"i1": {"id": "i1"}}
    out = {
        "topic": "t",
        "topic_kind": "question",
        "intro": "1인가구가 12,000가구 늘어난 것은 집값 때문입니다.",
        "picked": [{"id": "i1", "why": ""}],
        "wrapup": {"summary": [{"text": "x", "refs": ["i9"]}], "supports": [], "against": [],
                   "missing": []},
    }  # fmt: skip
    problems = insight_report.check(out, cands, allowed="1인가구")
    assert any("12,000" in p for p in problems)
    assert any("때문" in p for p in problems)
    assert any("i9" in p for p in problems)


def _out(**over):
    base = {
        "topic": "t",
        "topic_kind": "question",
        "intro": "",
        "picked": [{"id": "i1", "why": ""}],
        "wrapup": {"summary": [], "supports": [], "against": [], "missing": []},
    }
    return insight_report.shape(base | over)


def test_user_topic_with_banned_word_is_not_checked():
    out = _out(topic="카페 창업이 필요한지 판단의 근거")
    assert insight_report.check(out, {"i1": {}}, "", topic_given=True) == []
    assert insight_report.check(out, {"i1": {}}, "", topic_given=False)


def test_malformed_llm_output_is_shaped_not_crashing():
    out = insight_report.shape({"picked": ["i1", "i1", 3], "wrapup": "x"})
    assert out["picked"] == [{"id": "i1", "why": ""}, {"id": "i1", "why": ""}]
    problems = insight_report.check(out, {"i1": {}}, "")
    assert any("두 번" in p for p in problems) and any("topic" in p for p in problems)


def test_numbers_match_whole_not_substring():
    out = _out(intro="서울이 3배 많습니다.")
    assert insight_report.check(out, {"i1": {}}, "2023년 서울 인구")
    assert (
        insight_report.check(_out(intro="2023년 기준입니다."), {"i1": {}}, "2023년 서울 인구") == []
    )


def test_report_text_for_insight_content():
    from app.services import ask_session

    text = ask_session.report_text(
        {"kind": "insight", "topic": "주제", "insights": [{"statement": "A가 늘었습니다."}],
         "wrapup": {"summary": [{"text": "정리 문장", "refs": []}]}, "limits": ["한계"]}
    )  # fmt: skip
    assert text.startswith("주제") and "1. A가 늘었습니다." in text and "- 정리 문장" in text
