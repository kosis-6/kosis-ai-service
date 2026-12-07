"""미래 값은 되묻지 않고 장래추계로 먼저 답한다 (원칙 8, 12/07 지연 — 그 전 세진: 먼저 볼 방법을 물음).

조회 담당 지시문 · 표 찾기 도구의 수록 기간."""

import asyncio

from app.agent import integrated, router
from app.prompts import integrated as prompt


def test_agent_prompt_has_future_rule_only_with_stats(monkeypatch):
    monkeypatch.setattr(prompt, "STATS", True)
    on = prompt.agent_system()
    assert "8. 미래 값" in on
    assert "find_tables" in on
    assert "되묻지 않고 바로" in on
    # 방법을 말하지 않은 미래 질문은 '장래추계'로 넘긴다 — '어떻게 될 거 같아'가 '예측해 줘'로 바뀌어
    # 공식 추계 대신 지난 추세 예측이 되던 것 (12/07 세진)
    assert "[지역] [해]년 [대상] 장래추계" in on
    monkeypatch.setattr(prompt, "STATS", False)
    off = prompt.agent_system()
    assert "8. 미래 값" not in off
    assert "find_tables" not in off
    assert "{future_rule}" not in off


def test_with_years_marks_span_and_projection(monkeypatch):
    spans = {"OBS": (2015, 2024), "PROJ": (2022, 2072), "NONE": None}
    monkeypatch.setattr(integrated.askflow_plan, "_span", lambda t: spans[t])
    monkeypatch.setattr(integrated.askflow_plan, "is_projection_table", lambda t: t == "PROJ")
    got = integrated._with_years(  # noqa: SLF001
        [
            {"tbl_id": "OBS", "name": "외국인"},
            {"tbl_id": "PROJ", "name": "장래"},
            {"tbl_id": "NONE"},
        ]
    )
    assert got[0] == {
        "tbl_id": "OBS",
        "name": "외국인",
        "years": "2015~2024년",
        "projection": False,
    }
    assert got[1]["years"] == "2022~2072년" and got[1]["projection"] is True
    assert got[2]["years"] is None


def test_find_tables_tool_returns_years(monkeypatch):
    async def fake_find(text):
        return {"pick": {"tbl_id": "OBS"}}

    async def fake_list(st):
        return [{"tbl_id": "OBS", "name": "외국인", "org": "행정안전부", "picked": True}]

    monkeypatch.setattr(integrated.engine, "find_tables", fake_find)
    monkeypatch.setattr(integrated.engine, "table_list", fake_list)
    monkeypatch.setattr(integrated.askflow_plan, "_span", lambda t: (2015, 2024))
    monkeypatch.setattr(integrated.askflow_plan, "is_projection_table", lambda t: False)
    obs, st = asyncio.run(
        integrated._run_tool(  # noqa: SLF001
            {"tool": "find_tables", "input": "거제시 외국인 수 연도별 추이"}, "S1", {}
        )
    )
    assert obs["tables"][0]["years"] == "2015~2024년"
    assert obs["tables"][0]["projection"] is False
    assert st == {"pick": {"tbl_id": "OBS"}}


ASKED = {
    "user": "2030년 서울시 인구는 어떻게 될 거 같아?",
    "answer": "…",
    "asked": True,
    "options": [
        "실제 값 보기 — 주민등록인구 (2008~2025년)",
        "공식 추계 보기 — 추계인구/시도 (1970~2052년)",
    ],
    "evidence": [],
}


def test_picked_option_is_clarify_reply_whatever_jev_said():
    # 8003: Jev 가 버튼 글을 새 질문(new)으로 보고 서울 · 2030년을 빼고 조회했다
    jev = router.Route("numeric", "new", "jev", {"route": "numeric"})
    got = integrated._picked_option(jev, " 공식 추계 보기 — 추계인구/시도 (1970~2052년)", [ASKED])  # noqa: SLF001
    assert (got.route, got.relation) == ("numeric", "clarify_reply")
    assert got.trace["picked_option"] is True
    tables = router.Route("tables", "new", "jev", {"declined": True})
    got = integrated._picked_option(tables, ASKED["options"][0], [ASKED])  # noqa: SLF001
    assert (got.route, got.relation) == ("numeric", "clarify_reply")
    assert "declined" not in got.trace


def test_other_messages_keep_jev_choice():
    jev = router.Route("numeric", "new", "jev", {})
    assert integrated._picked_option(jev, "부산은?", [ASKED]) is jev  # noqa: SLF001
    not_asked = {**ASKED, "asked": False}
    assert integrated._picked_option(jev, ASKED["options"][0], [not_asked]) is jev  # noqa: SLF001
    assert integrated._picked_option(jev, ASKED["options"][0], []) is jev  # noqa: SLF001
