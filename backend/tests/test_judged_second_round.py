"""판정 고리 2회차: 다음 행동은 판정에 걸린 '다시 한 답'을 고친다 (11/29 PR 검토 #264/#265).
전에는 2회차도 처음 답을 검사 · 고쳐, retable 로 간 T2 답의 지적을 버린 T1 의 칸으로 고쳤다.
문장은 평가셋과 다르게 지어 썼다."""

import asyncio

import pytest

from app.services import answer_judge, ask_session, flow


def _answer(tbl: str, value: int, cells: str) -> dict:
    return {
        "status": "ok",
        "answer": f"{tbl} 표로 {value}명입니다.",
        "parsed": {"indicator": "출생아 수", "dynamic_spec": {"name": "출생아 수"}},
        "result": {"status": "ok", "value": value, "unit": "명"},
        "sources": [{"tbl_id": tbl}],
        "trace": {"dynamic": [{"tbl_id": tbl, "cells": cells, "status": "ok"}]},
    }


FIRST = "T1"
SECOND = "T2"


@pytest.fixture
def loop(monkeypatch: pytest.MonkeyPatch) -> dict:
    """판정은 정해 둔 차례대로, 행동은 정해 둔 결과를 내고 받은 답을 적는다"""
    box: dict = {"verdicts": [], "seen": [], "results": {}, "calls": []}
    monkeypatch.setattr(answer_judge, "enabled", lambda: True)

    async def verdict(shown, parsed, result):
        return box["verdicts"].pop(0)

    async def cells(res, verdict, found, asked=None):
        box["seen"].append(("cells", res["sources"][0]["tbl_id"], verdict["reason"]))
        return {"cells": verdict["reason"] == "조건이 빠짐", "fits": True, "blocked": None}

    def act(name):
        async def run(res, *a, **k):
            box["calls"].append(name)
            box["seen"].append((name, res["sources"][0]["tbl_id"], None))
            return box["results"].get(name), name

        return run

    async def attach(res, asked):
        return None

    monkeypatch.setattr(answer_judge, "verdict", verdict)
    monkeypatch.setattr(ask_session, "repick_cells", cells)
    monkeypatch.setattr(ask_session, "_repick_compute", act("repick"))
    monkeypatch.setattr(ask_session, "_retable", act("retable"))
    monkeypatch.setattr(ask_session, "_replan_compute", act("replan"))
    monkeypatch.setattr(ask_session, "_attach_cards", attach)
    return box


def _judged(res: dict) -> dict:
    async def run():
        flow.start()
        ask_session._found_now.set(None)
        ask_session._retry_found.set(None)
        await ask_session._judged(res, None, res["question"], None)

    asyncio.run(run())
    return res


def _first() -> dict:
    return {**_answer(FIRST, 100, "계"), "request_type": ask_session.NEW, "question": "출생아"}


def retry(reason: str, missing: str = "-") -> dict:
    return {"verdict": "retry", "reason": reason, "missing": missing}


OK = {"verdict": "ok", "reason": "", "missing": ""}


def test_second_round_fixes_the_answer_the_judge_just_rejected(loop: dict) -> None:
    """T1 답 '대상이 다름' → retable(T2) → T2 답 '조건이 빠짐: 여자' → repick 은 T2 를 고친다"""
    loop["verdicts"] = [retry("대상이 다름"), retry("조건이 빠짐", "여자"), OK]
    loop["results"] = {
        "retable": _answer(SECOND, 200, "남자"),
        "repick": _answer(SECOND, 90, "여자"),
    }
    res = _judged(_first())
    assert loop["calls"] == ["retable", "repick"]
    assert ("cells", SECOND, "조건이 빠짐") in loop["seen"]
    assert ("repick", SECOND, None) in loop["seen"]
    assert ("cells", FIRST, "조건이 빠짐") not in loop["seen"]
    assert res["result"]["value"] == 90  # 판정을 통과한 답으로 바뀜
    record = res["trace"]["answer_judge"]
    assert record["replaced"]["attempt"] == 2
    assert FIRST in record["tried_tables"]


def test_all_failing_does_not_return_the_rejected_answer(loop: dict) -> None:
    """두 회차 모두 판정에 걸리면 검증된 대체 답이 없다: 거부된 처음 답(값 100)을 내지 않는다"""
    loop["verdicts"] = [retry("대상이 다름"), retry("조건이 빠짐", "여자"), retry("조건이 빠짐")]
    loop["results"] = {
        "retable": _answer(SECOND, 200, "남자"),
        "repick": _answer(SECOND, 90, "여자"),
    }
    res = _judged(_first())
    assert loop["calls"] == ["retable", "repick"]
    assert res["status"] == "partial_match" and "value" not in (res.get("result") or {})
    assert res["trace"]["answer_judge"]["end"]["case"] == "답변 불가"


def test_tables_of_rejected_answers_are_not_picked_again() -> None:
    record: dict = {}
    first = {**_first(), "trace": {"answer_judge": record}}
    again = _answer(SECOND, 200, "남자")

    async def run():
        ask_session._retry_found.set(None)
        return ask_session._now_fixing(first, again, record)

    cur = asyncio.run(run())
    assert cur is again and cur["trace"]["answer_judge"] is record
    # retable 이 뺄 표: 지금 답(T2)과 앞 회차에 걸린 답(T1) 모두
    assert {FIRST, SECOND} <= ask_session.used_tables(cur)


def test_replan_package_becomes_this_turns_package() -> None:
    new_found = {"handoff": {"targets": []}, "search_session": "새"}

    async def run(found):
        ask_session._found_now.set({"handoff": {}, "search_session": "옛"})
        ask_session._retry_found.set(found)
        ask_session._now_fixing(_first(), _answer(SECOND, 1, "계"), {})
        return ask_session._found_now.get()

    assert asyncio.run(run(new_found)) is new_found
    # replan 이 아닌 행동(retable · repick)의 답이면 꾸러미를 그대로 둔다
    assert asyncio.run(run(None))["search_session"] == "옛"
