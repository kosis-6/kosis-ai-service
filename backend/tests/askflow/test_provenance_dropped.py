"""'이렇게 구했어요': 계산에서 뺀 칸 · 순위 결과는 1위부터 (12/07)"""

from app.askflow import provenance, tables
from app.askflow.exec.frame import Frame, Key
from app.askflow.nodes import compute


def _frame(names: dict[str, float]) -> Frame:
    return Frame({Key(r, 2025, ""): v for r, v in names.items()}, unit="호")


def test_dropped_cells_of_one_input_step():
    src = _frame({"전국": 9.0, "동부": 7.0, "서울": 3.0, "부산": 2.0})
    out = _frame({"서울": 1.0, "부산": 2.0})
    env = {"v": src, "s1": out}
    assert compute._dropped(env, {"id": "s1", "in": ["v"]}, out) == ["동부", "전국"]
    # 새 칸을 만든 연산(입력에 없던 칸)이나 입력 둘인 연산은 비교하지 않는다
    assert compute._dropped(env, {"id": "s1", "in": ["v"]}, _frame({"합": 1.0})) == []
    assert compute._dropped(env, {"id": "s1", "in": ["v", "v"]}, out) == []


def test_rank_result_sorted_and_dropped_carried(monkeypatch):
    monkeypatch.setattr(tables, "meta", lambda t: None)
    state = {
        "plan": {
            "values": [{"id": "v", "measure": "아파트 수"}],
            "steps": [{"id": "s1", "op": "rank", "in": ["v"]}],
        },
        "cells": {"found": {}, "missing": []},
        "facts": {
            "values": {"v": {"cells": [{"region": "서울", "period": 2025, "text": "3"}]}},
            "steps": [
                {
                    "id": "s1",
                    "op": "rank",
                    "in": ["v"],
                    "result": [
                        {"region": "부산", "period": 2025, "value": 2.0, "text": "2위"},
                        {"region": "서울", "period": 2025, "value": 1.0, "text": "1위"},
                    ],
                    "cells_total": 2,
                    "dropped": ["동부", "전국"],
                }
            ],
        },
    }
    got = provenance.build(state)
    (step,) = got["steps"]
    assert step["result"][0].startswith("서울") and step["more"] == 0
    assert step["dropped"] == ["동부", "전국"]
    assert got["values"][0]["dropped"] == ["동부", "전국"]
