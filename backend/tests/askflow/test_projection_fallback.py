"""실제 값 질문에 추계 표를 막은 뒤 (12/07):
되묻지 않고 다른 표 · 다시 검색으로, 끝까지 없으면 추계로 볼지 묻기"""

from datetime import date

import pytest

from app.askflow.nodes import plan as plan_node

PROJ, OBS = "T_PROJ", "T_OBS"
META = {
    PROJ: {"name": "주요 연령계층별 추계인구", "survey": "장래인구추계"},
    OBS: {"name": "연령별 주민등록인구", "survey": "주민등록인구통계"},
}


@pytest.fixture(autouse=True)
def _tables(monkeypatch):
    monkeypatch.setattr(plan_node.tables, "meta", lambda t: META.get(t))
    monkeypatch.setattr(plan_node.catalog, "periods", lambda t: {"A": (2022, 2023, 2072)})
    for f in ("validate", "same_point_errors", "unread_year_errors"):
        monkeypatch.setattr(plan_node, f, lambda *a, **k: [])


def _plan(table):
    return {"status": "ready", "values": [{"id": "a", "table": table}]}


def _state(table, attempts):
    return {
        "plan": _plan(table),
        "plan_attempts": attempts,
        "pick": {"tbl_id": PROJ, "fallback": [OBS]},
        "route": {"question_full": "전라남도 노인 인구 비율"},
        "trace": [],
    }


def test_block_message_does_not_ask_to_clarify():
    errs = plan_node.projection_errors(_plan(PROJ), "전라남도 노인 인구 비율", date(2026, 12, 7))
    assert errs and "clarify" not in errs[0] and "비워" in errs[0]
    assert plan_node.projection_tables(_plan(PROJ), "노인 비율", date(2026, 12, 7)) == [PROJ]
    # 추계를 원한 질문 · 실제 값 표는 막지 않음
    today = date(2026, 12, 7)
    assert plan_node.projection_errors(_plan(PROJ), "2040년 노인 비율 전망", today) == []
    assert plan_node.projection_errors(_plan(OBS), "노인 비율", date(2026, 12, 7)) == []


def test_wants_projection():
    today = date(2026, 12, 7)
    assert not plan_node.wants_projection("전라남도 노인 인구 비율", today)
    assert plan_node.wants_projection("2040년 노인 비율", today)
    assert plan_node.wants_projection("노인 비율 장래추계로", today)


def test_check_records_blocked_and_retries_first():
    out = plan_node.check(_state(PROJ, 1))
    assert out["plan_errors"] and out["blocked_projection"] == [PROJ]
    assert "plan" not in out  # 아직 다시 쓰기 남음 → 되묻지 않음


def test_check_offers_projection_after_last_attempt():
    out = plan_node.check(_state(PROJ, plan_node.MAX_ATTEMPTS))
    assert out["plan_errors"] == []
    c = out["plan"]["clarify"]
    assert out["plan"]["status"] == "clarify" and c["kind"] == plan_node.PROJECTION_CHOICE
    assert c["table"] == PROJ and "2022~2072년" in c["ask"]


def test_offer_after_compute_only_when_nothing_found():
    st = {"plan": _plan(None), "blocked_projection": [PROJ]}
    got = plan_node.offer_projection(st, has_value=False)
    assert got["plan"]["clarify"]["kind"] == plan_node.PROJECTION_CHOICE
    assert plan_node.offer_projection(st, has_value=True) == {}
    assert plan_node.offer_projection({"plan": _plan(None)}, has_value=False) == {}
