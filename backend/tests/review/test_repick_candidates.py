"""후보 칸 다시 계산 (repick 첫 단계, 11/26 · 11/27 합침안): 칸을 정하지 못해 합계 · 첫 후보로
답하고 후보를 남긴 답을 판정이 거절하면, 사용자에게 묻는 대신 후보 칸을 하나씩 넣어 판정이 고른다.
후보가 없거나 모두 걸리면 develop 의 repick(칸 잇기 → recell)으로 간다.
문장은 평가셋과 다르게 지어 썼다."""

import asyncio

import pytest

from app.services.ask import ask_session
from app.services.review import agent_action as aa
from app.services.review import answer_judge
from app.services.table_binding import dynamic_indicator

SETTLED = [
    {
        "dim_no": 3,
        "col": "c3_id",
        "dim_name": "거주기간별",
        "chosen": "0",
        "options": [["1", "1년미만"], ["2", "1~5년"]],
    }
]
RES = {
    "status": "ok",
    "answer": "서울 1인 가구는 100가구입니다.",
    "parsed": {
        "type": "value",
        "indicator": "1인 가구 수",
        "regions": ["서울"],
        "dynamic_spec": {"name": "표 지표"},
    },
    "result": {"status": "ok", "value": 100, "tbl_id": "DT_X", "settled": SETTLED},
    "sources": [{"tbl_id": "DT_X"}],
    "trace": {},
}


def test_settled_answer_has_cells_to_fix() -> None:
    """후보를 남긴 답은 '고칠 칸 있음' → 조건이 빠짐 · 대상이 다름이면 repick 이 먼저"""
    assert ask_session._settled_options(RES) == SETTLED
    v = {"verdict": "retry", "reason": "대상이 다름", "missing": ""}
    a = aa.choose(v, cells=True, fits=True)
    assert (a.name, a.fallback) == (aa.REPICK, aa.RETABLE)
    assert ask_session._settled_options({"result": {"status": "ok"}}) == []


def test_judge_summary_names_the_unsettled_cells() -> None:
    text = answer_judge.describe(RES["result"], RES["parsed"])
    assert "정하지 못한 칸: 거주기간별 — 1년미만 · 1~5년 중 하나 (합계나 첫 후보로 답함)" in text


def _patch(monkeypatch: pytest.MonkeyPatch, verdicts: dict[str, str]):
    calls: list[tuple[str, dict]] = []

    async def fake_try(tbl_id, org_id, question, parsed, trace, forced, *a, **kw):
        code = forced[3]
        calls.append((tbl_id, forced))
        if code == "1":
            return None, None  # 1년미만 칸은 계산 실패
        return {
            "status": "ok",
            "answer": f"칸 {code}",
            "parsed": parsed,
            "result": {"value": 7},
        }, None

    async def verdict(question, parsed, result):
        return {
            "verdict": verdicts.get(str(result.get("value")), "retry"),
            "reason": "r",
            "missing": "",
        }

    monkeypatch.setattr(dynamic_indicator, "_try", fake_try)
    monkeypatch.setattr(answer_judge, "verdict", verdict)
    return calls


def test_candidates_are_tried_one_by_one_and_the_judge_picks(monkeypatch) -> None:
    calls = _patch(monkeypatch, {"7": "ok"})
    again, how = asyncio.run(ask_session._repick_candidates(dict(RES), "서울 1~5년 1인 가구"))
    assert again is not None and again["answer"] == "칸 2" and how == "후보 칸 다시 (1~5년)"
    assert again["_prejudged"]["verdict"] == "ok"
    assert [f for _, f in calls] == [{3: "1"}, {3: "2"}]  # 고른 칸(0)은 건너뜀


def test_repick_tries_candidates_before_rebinding(monkeypatch) -> None:
    """repick: 후보가 통과하면 칸 잇기 → recell 로 가지 않는다. 모두 걸리면 그쪽으로"""
    _patch(monkeypatch, {"7": "ok"})
    rebind: list[str] = []

    async def compute(*a, **kw):
        rebind.append("칸 잇기")
        return None

    monkeypatch.setattr(dynamic_indicator, "compute_from_handoff", compute)
    verdict = {"reason": "대상이 다름", "missing": "1~5년"}
    again, how = asyncio.run(ask_session._repick_compute(dict(RES), verdict, "q"))
    assert how == "후보 칸 다시 (1~5년)" and rebind == []

    _patch(monkeypatch, {})
    res = {**RES, "trace": {}}
    again, how = asyncio.run(ask_session._repick_compute(res, verdict, "q"))
    assert again is None and how == "같은 표에서 칸 다시"
    assert [t["cell"] for t in res["trace"]["answer_judge"]["repick_candidates"]] == [
        "1년미만",
        "1~5년",
    ]


def test_candidates_need_settled_and_a_table() -> None:
    plain = {**RES, "result": {"status": "ok", "value": 1}}
    assert asyncio.run(ask_session._repick_candidates(plain, "q")) == (None, "후보 칸 다시")
