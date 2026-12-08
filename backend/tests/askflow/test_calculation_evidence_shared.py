"""공용 근거 기록 하나로 (12/08): 답 쓰기 · 로그는 앞 몇 칸, 화면은 같은 기록에서 칸을 더"""

from app.askflow import calculation_evidence as ce
from app.askflow import provenance, tables
from app.askflow.exec.fetch import CellSpec


def _state(n_cells: int, n_result: int) -> dict:
    spec = CellSpec(table="T", item=1, axes={1: [10, 11]}, period={}, each={1}, items=(1, 2, 3))
    cells = [
        {"region": f"r{i}", "period": 2025, "text": str(i), "value": i} for i in range(n_cells)
    ]
    result = [
        {"region": f"r{i}", "period": 2025, "text": f"{i}위", "value": i} for i in range(n_result)
    ]
    return {
        "plan": {"values": [{"id": "v", "measure": "신자 수"}], "steps": []},
        "cells": {"found": {"v": {"spec": spec}}, "missing": []},
        "facts": {
            "values": {"v": {"cells": cells}},
            "steps": [
                {"id": "s1", "op": "rank", "in": ["v"], "result": result, "cells_total": n_result}
            ],
        },
    }


def test_collect_keeps_items_each_and_cuts_step_results():
    got = ce.collect(_state(10, 50))
    v = got["inputs"]["v"]
    assert v["items"] == [1, 2, 3] and v["each"] == [1]
    assert len(v["cells"]) == ce.MAX_INPUT_CELLS and v["omitted"] == 10 - ce.MAX_INPUT_CELLS
    (step,) = got["steps"]
    assert len(step["result"]) == ce.MAX_INPUT_CELLS and step["cells_total"] == 50


def test_screen_record_reads_the_shared_record_with_more_cells(monkeypatch):
    monkeypatch.setattr(tables, "meta", lambda t: None)
    monkeypatch.setattr(provenance.catalog, "axes", lambda t: [])
    got = provenance.build(_state(10, 50))
    (value,) = got["values"]
    assert len(value["cells"]) == 10 and value["more"] == 0  # 화면은 한도가 커서 다 보인다
    assert value["table"]["id"] == "T" and value["item"] == "1, 2, 3"
    (step,) = got["steps"]
    assert len(step["result"]) == 50 and step["more"] == 0
