"""Provenance from the cells that were actually read and the steps that ran."""

from typing import Any

MAX_INPUT_CELLS = 6


def collect(state: dict[str, Any]) -> dict[str, Any]:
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
        inputs[vid] = {
            "label": labels.get(vid, vid),
            "table": spec.table if spec else cell.get("table"),
            "item": spec.item if spec else None,
            "filters": {str(axis): codes for axis, codes in spec.axes.items()} if spec else {},
            "sources": value.get("source") or [],
            "unit": value.get("unit"),
            "cells": rows[:MAX_INPUT_CELLS],
            "omitted": max(0, len(rows) - MAX_INPUT_CELLS),
        }
    steps = facts.get("steps") or []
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
