"""자기 점검 (reflect.py, 12/06 실험): LLM · 그래프는 가짜로 바꿔 흐름만 본다."""

import asyncio

import pytest

from app.askflow import reflect
from app.askflow.llm import LLMResult


def _state(status="answered", tbl="T1"):
    return {
        "question": "q",
        "route": {"route": "numeric", "question_full": "q"},
        "pick": {"tbl_id": tbl, "why": "w"},
        "plan": {"restated": "q", "values": [], "steps": []},
        "cells": {"found": {}, "missing": []},
        "facts": {"shown": [], "values": {}},
        "answer": {"status": status, "text": "답"},
    }


@pytest.fixture
def fake(monkeypatch):
    calls = {"runs": [], "check": None}

    async def run(question, pending=None, reflection=None):
        calls["runs"].append(reflection)
        return _state(tbl="T2" if reflection else "T1")

    async def chat(system, user, schema, **kw):
        return LLMResult(dict(calls["check"]), "fake")

    monkeypatch.setattr(reflect.graph, "run", run)
    monkeypatch.setattr(reflect, "chat_json", chat)
    monkeypatch.setattr(reflect, "evidence", lambda s: "증거")
    return calls


def _events(question="q"):
    async def go():
        return [ev async for ev in reflect.stream(question)]

    return asyncio.run(go())


WRONG = {"verdict": "wrong", "problems": [{"stage": "table", "what": "x"}], "retry": "pick",
         "hint": "다른 표", "user_note": "앗, 표를 잘못 골랐네요. 다시 계산해 볼게요."}  # fmt: skip


def test_ok_keeps_first(fake):
    fake["check"] = {"verdict": "ok", "problems": [], "retry": "pick", "hint": "", "user_note": ""}
    ev = _events()
    assert [e["type"] for e in ev] == ["answer", "check", "done"]
    assert len(fake["runs"]) == 1  # 다시 돌지 않음 (ok 인데 retry 를 적어도 무시)


def test_wrong_reruns_with_hint(fake):
    fake["check"] = WRONG
    ev = _events()
    assert [e["type"] for e in ev] == ["answer", "check", "reflect", "answer", "done"]
    hint = fake["runs"][1]
    assert hint["prev"]["tbl_id"] == "T1" and "다른 표" in hint["text"]
    assert ev[2]["note"].startswith("앗")
    assert ev[3]["revised"] is True


def test_wrong_without_hint_does_not_rerun(fake):
    fake["check"] = {**WRONG, "hint": " "}
    assert [e["type"] for e in _events()] == ["answer", "check", "done"]


def test_user_note_language_check(fake):
    fake["check"] = {**WRONG, "user_note": "앗, 시군구 결과를它所 속한 시도로 못 이었네요."}
    ev = _events()
    assert ev[2]["note"] == reflect.DEFAULT_NOTE


def test_refused_is_not_checked(fake, monkeypatch):
    async def run(question, pending=None, reflection=None):
        return _state(status="refused")

    monkeypatch.setattr(reflect.graph, "run", run)
    assert [e["type"] for e in _events()] == ["answer", "done"]


def test_rerun_failure_keeps_first_answer(fake, monkeypatch):
    fake["check"] = WRONG
    n = {"i": 0}

    async def run(question, pending=None, reflection=None):
        n["i"] += 1
        return _state(status="answered" if n["i"] == 1 else "failed")

    monkeypatch.setattr(reflect.graph, "run", run)
    types = [e["type"] for e in _events()]
    assert "keep_first" in types and types.count("answer") == 1


def test_revise_for_screen_path(fake):
    """/ask 경로용 revise: 진행 안내를 띄우고, 고친 상태와 고친 정보를 돌려준다"""
    fake["check"] = WRONG
    said = []

    async def rerun(reflection):
        assert "다른 표" in reflection["text"]
        return _state(tbl="T2")

    async def go():
        return await reflect.revise(_state(), rerun, said.append)

    state, info = asyncio.run(go())
    assert state["pick"]["tbl_id"] == "T2" and info["first_text"] == "답"
    assert said == ["답 점검", WRONG["user_note"]] and not info["kept_first"]
    fake["check"] = {"verdict": "ok", "problems": [], "retry": "none", "hint": "", "user_note": ""}
    state, info = asyncio.run(go())
    assert info is None and state["pick"]["tbl_id"] == "T1"
