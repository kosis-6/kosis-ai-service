"""Shared presentation data for integrated lookup and calculation results."""

import re
from typing import Any

REFERENCE = re.compile(r"\[\[([SC]\d+(?:#\d+)?)\]\]")
REFERENCE_LINE = re.compile(r"\s*(?:[-*]\s+)?\[\[([SC]\d+(?:#\d+)?)\]\]\s*")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
TIME_SUFFIX = re.compile(r"\s*(?:년|월|일|분기|반기)")


def source_cards(records: list[dict]) -> list[dict]:
    return list(
        {
            card["tbl_id"]: card
            for record in records
            for card in record.get("source_cards") or []
            if card.get("tbl_id")
        }.values()
    )


def combined(rid: str, call: dict, result: dict, refs: dict) -> dict[str, Any]:
    operands = [refs[ref] for ref in result["inputs"]]
    label = call.get("label") or "계산 결과"
    regions = list(dict.fromkeys(o["region"] for o in operands if o.get("region")))
    region = " · ".join(regions)
    period_label = result["period"]
    period = int(period_label) if period_label and period_label.isdigit() else None
    compared = result.get("compared_periods") or []
    cell = {
        "ref": rid,
        "region": region or None,
        "period": period,
        "label": label,
        "where": " ".join(filter(None, (region, period_label or " → ".join(compared)))),
        "text": result["text"],
        "value": result["value"],
    }
    cards = source_cards(operands)
    return {
        "id": rid,
        "tool": "combine",
        "label": label,
        "op": call["op"],
        "ref": rid,
        "text": result["text"],
        "how": result["how"],
        "results": [
            {
                "from": rid,
                "kind": "ratio" if result["unit"] == "%" else "number",
                "label": label,
                "unit": result["unit"],
                "cells": [cell],
            }
        ],
        "source_cards": cards,
        "sources": list(dict.fromkeys(s for o in operands for s in o.get("sources") or [])),
        "calculation": {
            "inputs": {
                ref: {
                    **{
                        k: operand.get(k)
                        for k in ("where", "period", "text", "value", "unit", "sources", "from")
                    },
                    **(
                        {"lookup": operand["calculation"]}
                        if "#" in ref and operand.get("calculation")
                        else {}
                    ),
                }
                for ref, operand in zip(result["inputs"], operands, strict=True)
            },
            "steps": [{"id": rid, "op": call["op"], "in": result["inputs"]}],
            **({"compared_periods": compared} if compared else {}),
        },
    }


def statements(observations: list[dict]) -> dict[str, str]:
    return {
        c["ref"]: " · ".join(dict.fromkeys(filter(None, (r.get("label"), c.get("where")))))
        + f": {c['text']}"
        for o in observations
        for r in o.get("results") or []
        for c in r.get("cells") or []
        if c.get("ref") and c.get("text") and c["text"] != "못 냄"
    }


def validate_draft(answer: str, facts: dict[str, str]) -> list[str]:
    refs = REFERENCE.findall(answer)
    lines = [REFERENCE_LINE.fullmatch(line) for line in answer.splitlines()]
    errors = [f"없는 결과 참조 {ref}" for ref in dict.fromkeys(refs) if ref not in facts]
    if not refs or len(refs) != sum(match is not None for match in lines):
        errors.append("통계 결과 참조를 독립된 줄에 표시해야 함")
    prose = REFERENCE.sub("", answer)
    if any(not TIME_SUFFIX.match(prose[m.end() :]) for m in NUMBER.finditer(prose)):
        errors.append("통계 수치와 계산식은 코드가 넣으므로 직접 적을 수 없음")
    return errors


def render_draft(answer: str, facts: dict[str, str]) -> str:
    return REFERENCE.sub(lambda m: facts[m[1]], answer)
