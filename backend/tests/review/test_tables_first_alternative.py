"""사전 연도 · 연령 구간 대안은 통계표에서 물은 조건을 먼저 찾는다 · 판정은 밝힌 대안을
걸지 않는다 (11/28 PR 검토, #268 후속)"""

import asyncio

import pytest

from app.services.ask import ask_session
from app.services.observability import flow
from app.services.retrieval import table_guide
from app.services.table_binding import dynamic_indicator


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


def test_dictionary_age_alternative_also_looks_at_tables_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """사전 연령 구간 대안도 통계표에서 물은 구간을 먼저 찾는다 (11/29). 통계표에는 물은 구간
    그대로 보낸다 (응답의 parsed 에는 대안이 바꾼 구간이 덮여 있다)"""
    from app.core.config import get_settings
    from app.services import qa

    monkeypatch.setattr(get_settings(), "alternative_answer", True)
    miss = {"status": "band_mismatch", "available_band_ranges": [[20, 24], [25, 29]]}
    monkeypatch.setattr(
        qa.computing, "compute", lambda q: {"status": "ok", "value": 5, "indicator": "사망자 수"}
    )
    q = {"type": "value", "indicator": "사망자 수", "ages": [[23, 27]], "year": 2023}
    marked = qa._substituted(q, miss)
    cc = marked["changed_condition"]
    assert (cc["name"], cc["to"], cc["tables_first"]) == ("연령", "25~29세", True)
    assert cc["asked"]["ages"] == [[23, 27]]

    seen: dict = {}

    async def compute(question, parsed, found, trace):
        seen["ages"] = parsed.get("ages")
        return {"status": "ok", "answer": "2023년 23~27세 사망자 수는 7명입니다.", "result": {}}

    _tables(monkeypatch, None)
    monkeypatch.setattr(dynamic_indicator, "compute_from_handoff", compute)
    res = {
        **_alt_answer(),
        "parsed": {"indicator": "사망자 수", "ages": [[25, 29]], "year": 2023},
        "result": marked,
    }
    assert _run(res) is True
    assert seen["ages"] == [[23, 27]] and res["answer"].startswith("2023년 23~27세")


def test_table_band_mismatch_tries_the_nearest_band() -> None:
    """표 경로: 검사는 연령 ✔인데 계산이 구간 불일치로 끝난 표도 가장 가까운 구간으로 (11/29)"""
    res = {
        "status": "band_mismatch",
        "result": {"status": "band_mismatch", "available_band_ranges": [[20, 24], [25, 29]]},
    }
    swap = dynamic_indicator._band_mismatch_swap({"type": "value", "ages": [[23, 27]]}, res)
    assert swap is not None and (swap.before, swap.after) == ("23~27세", "25~29세")
    assert dynamic_indicator._band_mismatch_swap({"ages": [[23, 27]]}, {"status": "ok"}) is None
    same = {**res, "result": {**res["result"], "available_band_ranges": [[23, 27]]}}
    assert dynamic_indicator._band_mismatch_swap({"ages": [[23, 27]]}, same) is None


def _found_without_the_year(**over) -> dict:
    first = {
        "tbl_nm": "한국국적을 취득한 자-혼인 귀화자(계)",
        "period": "2007~2015",
        "checks": {"target": True, "year": False},
        **over,
    }
    return {
        "status": "partial_match",
        "answer": "표 안내",
        "recommendations": [first],
        "handoff": {"understanding": {"conditions": {"year": 2022}}},
    }


def test_guide_says_which_years_the_asked_statistics_has() -> None:
    expected = (
        "'한국국적을 취득한 자-혼인 귀화자(계)' 통계는 2007~2015년 자료만 있어 "
        "2022년 값은 없습니다."
    )
    found = _found_without_the_year()
    assert table_guide.year_missing(found) == expected
    refused = {"parsed": {"gate_reasons": ["다른 칸으로 낸 사전 값"]}}
    assert table_guide.tables_answer(found, refused)["answer"].startswith(expected)


@pytest.mark.parametrize(
    "over",
    [
        {"checks": {"target": True, "year": True}},
        {"checks": {"target": True, "year": False, "sex": False}},  # 해 말고도 맞지 않는다
        {"checks": {"year": False}},  # 물은 대상의 표인지 모른다
        {"period": None},
    ],
)
def test_guide_does_not_blame_the_year_for_other_reasons(over) -> None:
    assert table_guide.year_missing(_found_without_the_year(**over)) is None
