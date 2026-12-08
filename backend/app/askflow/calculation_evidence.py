"""Provenance from the cells that were actually read and the steps that ran.

엔진이 실제로 읽은 칸과 수행한 연산의 공용 기록 (12/08 세진: 근거 기록을 하나로).
- 답 쓰기 · 검증 · 보고서 · 요청 로그는 collect(state) — 값 · 연산 결과마다 앞 몇 칸만
- 화면 '이렇게 구했어요'(provenance.build)는 collect(state, max_cells=...) 위에서 이름만 붙인다
"""

from typing import Any

MAX_INPUT_CELLS = 6


def _cut_step(step: dict[str, Any], max_cells: int) -> dict[str, Any]:
    """연산 결과 칸(result)도 같은 한도로 — 요청 로그 · 관찰에 칸이 통째로 실리지 않게"""
    result = step.get("result")
    if not isinstance(result, list) or len(result) <= max_cells:
        return step
    return {
        **step,
        "result": result[:max_cells],
        "cells_total": step.get("cells_total") or len(result),
    }


def collect(state: dict[str, Any], max_cells: int = MAX_INPUT_CELLS) -> dict[str, Any]:
    facts = state.get("facts") or {}
    found = (state.get("cells") or {}).get("found") or {}
    plan = state.get("plan") or {}
    labels = {
        v["id"]: v.get("measure") or v["id"]
        for v in plan.get("values") or []
        if isinstance(v, dict) and v.get("id")
    }
    inputs = {}
    for vid, value in (facts.get("values") or {}).items():
        cell = found.get(vid) or {}
        spec = cell.get("spec")
        rows = value.get("cells") or []
        items = tuple(getattr(spec, "items", ()) or ()) if spec else ()
        each = getattr(spec, "each", None) if spec else None
        inputs[vid] = {
            "label": labels.get(vid, vid),
            "table": spec.table if spec else cell.get("table"),
            "item": spec.item if spec else None,
            # 항목 축의 칸 여럿을 항목마다 읽은 값 (종교별 등) — 첫 항목만 남지 않게
            **({"items": list(items)} if len(items) > 1 else {}),
            # 칸을 따로 둔 축 (None 이면 지역 축만 따로)
            **({"each": sorted(each)} if each is not None else {}),
            "filters": {str(axis): codes for axis, codes in spec.axes.items()} if spec else {},
            "sources": value.get("source") or [],
            "unit": value.get("unit"),
            "cells": rows[:max_cells],
            "omitted": max(0, len(rows) - max_cells),
        }
    steps = [_cut_step(s, max_cells) for s in facts.get("steps") or []]
    return {"inputs": inputs, "steps": steps} if inputs or steps else {}


def for_result(result_id: str, calculation: dict[str, Any]) -> dict[str, Any]:
    steps = {step["id"]: step for step in calculation.get("steps") or []}
    needed = set()
    pending = [result_id]
    while pending:
        ref = pending.pop()
        if ref in needed:
            continue
        needed.add(ref)
        pending.extend((steps.get(ref) or {}).get("in") or [])
    inputs = {ref: item for ref, item in (calculation.get("inputs") or {}).items() if ref in needed}
    selected = [step for ref, step in steps.items() if ref in needed]
    return {"inputs": inputs, "steps": selected} if inputs or selected else {}
