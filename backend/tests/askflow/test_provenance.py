"""'이렇게 구했어요' 기록 (askflow/provenance.py, 12/07): 엔진 상태를 고치지 않고 그대로 옮긴다"""

from app.askflow import provenance, tables
from app.askflow.exec import catalog
from app.askflow.exec.catalog import Axis, Code
from app.askflow.exec.fetch import CellSpec

AXES = (
    Axis(0, "항목", False, (Code(10, "인구", "인구", 1),)),
    Axis(1, "행정구역", True, (Code(1, "전라남도", "전라남도", 1),)),
    Axis(
        2,
        "연령",
        False,
        tuple(Code(100 + i, f"{65 + 5 * i}세", f"{65 + 5 * i}세", 2) for i in range(10)),
    ),
)


def _state():
    spec = CellSpec(
        "T1", 10, {1: [1], 2: [100 + i for i in range(10)]}, {"kind": "latest"}, each=set()
    )
    return {
        "route": {"question_full": "전라남도 노인 인구 비율"},
        "plan": {
            "values": [
                {"id": "old", "measure": "65세 이상 인구", "period": {"kind": "latest"}},
                {"id": "all", "measure": "총인구", "period": {"kind": "year", "year": 2025}},
            ],
            "steps": [{"id": "s1", "op": "ratio", "in": ["old", "all"]}],
            "assumptions": [{"what": "노인", "chosen": "65세 이상", "why": "법 정의"}],
            "output": {"show": [{"from": "s1", "label": "고령 비율 결과"}]},
        },
        "cells": {
            "found": {
                "old": {"table": "T1", "spec": spec, "why": "65세 이상 칸 합", "changed": None}
            },
            "missing": ["all"],
        },
        "facts": {
            "values": {
                "old": {"cells": [{"region": "전라남도", "period": 2025, "text": "485,330명"}]}
            },
            "steps": [
                {
                    "id": "s1",
                    "op": "ratio",
                    "in": ["old", "all"],
                    "args": {"scale": 100},
                    "result": [{"region": "전라남도", "period": 2025, "text": "27.29%"}],
                    "missing": [],
                }
            ],
            "changed": [],
            "missing": ["all: 맞는 표 · 칸을 찾지 못함"],
        },
    }


def test_build_keeps_engine_record_without_llm_text(monkeypatch):
    monkeypatch.setattr(catalog, "axes", lambda t: AXES)
    monkeypatch.setattr(tables, "meta", lambda t: {"name": "주민등록 표"})
    state = _state()
    state["cells"]["found"]["old"]["changed"] = "LLM이 쓴 바꾼 조건"
    state["facts"]["changed"] = ["old: LLM이 쓴 바꾼 조건", "old: 옛 지역 코드로 읽음"]
    got = provenance.build(state)
    old, whole = got["values"]
    assert old["table"]["id"] == "T1" and old["table"]["name"] == "주민등록 표"
    assert old["item"] == "인구"
    region, age = old["axes"]
    assert region == {"axis": "행정구역", "cells": ["전라남도"]}
    # 칸이 많으면 앞 8개 + 개수, 모두 더한 축(each 빈 집합)은 '따로' 표시 없음
    assert age["cells"][-1] == "외 2개" and "each" not in age
    assert old["read_periods"] == ["2025년"] and old["cells"] == ["전라남도 · 2025년 = 485,330명"]
    assert "not_found" not in old
    assert whole["not_found"] and whole["asked_period"] == "2025년" and whole["table"] is None
    # LLM 이 쓴 설명(이유 · 가정 · 바꾼 조건)은 없고, 목표(값 · 결과 이름)만 goal 로 따로 있다
    text = str(got)
    for llm in ("65세 이상 칸 합", "법 정의", "LLM이 쓴"):
        assert llm not in text
    assert old["goal"] == "65세 이상 인구" and whole["goal"] == "총인구"
    assert got["steps"][0]["goal"] == "고령 비율 결과"
    assert got["changed"] == ["old: 옛 지역 코드로 읽음"]
    (step,) = got["steps"]
    assert step["op_ko"] == "비율" and step["n"] == 1
    assert step["in"] == [{"kind": "value", "n": 1}, {"kind": "value", "n": 2}]
    assert step["result"] == ["전라남도 · 2025년 = 27.29%"] and step["args"] == {"scale": 100}
    assert got["input"] == "전라남도 노인 인구 비율"


def test_no_plan_no_record():
    assert provenance.build({"plan": {}}) is None


def test_period_text():
    assert provenance.period_text({"kind": "last_n_years", "n": 10}) == "최근 10년"
    assert (
        provenance.period_text([{"kind": "year", "year": 2020}, {"kind": "latest"}])
        == "2020년 · 최신"
    )
    assert provenance.period_text({"kind": "모름"}) == "모름"
