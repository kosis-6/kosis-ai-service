"""엔진 → 대화 계층 결과 (engine.result)"""

from app.askflow import engine


def test_result_carries_compared_span(monkeypatch):
    """증감 결과가 비교한 두 시점을 대화 계층에도 넘긴다 (12/07: 5년 증감을 '전년 대비'로 씀)"""
    state = {
        "route": {"route": "numeric", "question_full": "q"},
        "pick": {"tbl_id": "T"},
        "plan": {"restated": "q", "steps": []},
        "facts": {
            "shown": [
                {"from": "s1", "label": "증감", "unit": "명", "meta": {"compare": [[2021, 2025]]},
                 "cells": [{"region": "춘천시", "period": 2025, "value": -4042.0,
                            "text": "-4,042명"}]},
            ],
            "values": {},
        },
        "answer": {"status": "answered"},
    }  # fmt: skip
    monkeypatch.setattr(engine.respond, "_sources", lambda st: [])
    out = engine.result(state)
    assert out["results"][0]["compared"] == "비교한 두 시점: 2021년 → 2025년, 4년 사이"
