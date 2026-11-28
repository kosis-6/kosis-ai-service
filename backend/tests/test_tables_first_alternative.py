"""사전 연도 대안(수록 기간 전 → 첫해)은 통계표에서 물은 해를 먼저 찾는다 · 판정은 밝힌 대안을
걸지 않는다 (11/28 PR 검토, #268 후속)"""

import asyncio

import pytest

from app.services import ask_session, dynamic_indicator, flow, table_guide


def _alt_answer() -> dict:
    return {
        "status": "ok",
        "answer": "미혼 인구는 2022년부터 자료가 있어 2020년 대신 2022년 값으로 답합니다.",
        "parsed": {"indicator": "미혼 인구", "year": 2020},
        "result": {
            "status": "ok",
            "value": 1,
            "changed_condition": {
                "name": "연도",
                "from": "2020년",
                "to": "2022년",
                "tables_first": True,
            },
        },
        "request_type": ask_session.NEW,
        "question": "2020년 미혼 인구",
    }


def _tables(monkeypatch: pytest.MonkeyPatch, computed: dict | None) -> None:
    async def find_tables(*a, **kw):
        return {"status": "ok", "handoff": {"targets": []}}

    async def compute(*a, **kw):
        return computed

    async def cards(res, asked):
        return None

    monkeypatch.setattr(table_guide, "find_tables", find_tables)
    monkeypatch.setattr(dynamic_indicator, "compute_from_handoff", compute)
    monkeypatch.setattr(ask_session, "_attach_cards", cards)


def _run(res: dict) -> bool:
    flow.start()
    return asyncio.run(ask_session._table_for_asked_year(res, None, res["question"], None))


def test_tables_first_only_for_marked_new_questions() -> None:
    res = _alt_answer()
    assert ask_session._tables_first(res)
    res["request_type"] = ask_session.CHANGE
    assert not ask_session._tables_first(res)
    plain = {**_alt_answer(), "result": {"status": "ok", "changed_condition": {"name": "연도"}}}
    assert not ask_session._tables_first(plain)


def test_table_with_the_asked_year_replaces_the_alternative(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table = {
        "status": "ok",
        "answer": "2020년 미혼 수는 734,880명입니다.",
        "result": {"status": "ok"},
    }
    _tables(monkeypatch, table)
    res = _alt_answer()
    assert _run(res) is True
    assert res["answer"].startswith("2020년") and res["request_type"] == ask_session.NEW


@pytest.mark.parametrize(
    "computed",
    [
        None,
        {"status": "out_of_range"},
        {"status": "ok", "clarification": {"prompt": "어느 칸을 볼까요?"}},
    ],
)
def test_no_table_value_keeps_the_alternative(
    monkeypatch: pytest.MonkeyPatch, computed: dict | None
) -> None:
    """어느 통계표로도 물은 해를 못 내면 사전의 대안(2022년)을 그대로 낸다.
    통계표 목록 안내로 바꾸지 않는다"""
    _tables(monkeypatch, computed)
    res = _alt_answer()
    assert _run(res) is False
    assert res["answer"].startswith("미혼 인구는 2022년부터")


def test_judge_reason_about_the_changed_condition_is_a_disclosed_alternative() -> None:
    res = _alt_answer()
    assert ask_session._disclosed_change(res, {"reason": "기간이 다름"})
    assert not ask_session._disclosed_change(res, {"reason": "계산이 빠짐"})
    res["result"]["changed_condition"]["name"] = "연령"
    assert ask_session._disclosed_change(res, {"reason": "조건이 빠짐"})
    assert not ask_session._disclosed_change({"result": {}}, {"reason": "기간이 다름"})


def test_dictionary_alternative_is_off_inside_a_table_candidate() -> None:
    """표 경로의 후보 표 하나를 계산하는 중(dynamic_spec)에는 사전 대안을 하지 않는다.
    후보를 모두 정확히 계산해 본 뒤 표 경로의 대안 단계로 간다 (11/28)"""
    from app.services import qa

    miss = {"status": "band_mismatch", "available_band_ranges": [(20, 29)]}
    q = {"type": "value", "ages": [[25, 29]], "dynamic_spec": {"name": "표"}}
    assert qa._substituted(q, miss) is miss
