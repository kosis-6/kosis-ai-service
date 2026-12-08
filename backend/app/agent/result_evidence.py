"""Shared presentation data for integrated lookup and calculation results."""

import re
from typing import Any

REFERENCE = re.compile(r"\[\[([SC]\d+(?:#\d+)?)\]\]")
REFERENCE_LINE = re.compile(r"\s*(?:[-*]\s+)?\[\[([SC]\d+(?:#\d+)?)\]\]\s*")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
TIME_SUFFIX = re.compile(r"\s*(?:년|월|일|분기|반기)")
OP_LABELS = {
    "add": "합계",
    "sum": "합계",
    "subtract": "차이",
    "diff": "차이",
    "ratio": "비율",
    "percent": "비율",
    "pct_change": "증감률",
}
OPERATORS = {
    "add": " + ",
    "sum": " + ",
    "subtract": " − ",
    "diff": " − ",
    "ratio": " ÷ ",
    "percent": " ÷ ",
}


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


def values(observations: list[dict]) -> dict[str, str]:
    """문장 안에 넣을 짧은 꼴: 값과 단위만 ('2,997,522가구'). 긴 꼴은 statements (12/08 세진 A안)"""
    return {
        c["ref"]: c["text"]
        for o in observations
        for r in o.get("results") or []
        for c in r.get("cells") or []
        if c.get("ref") and c.get("text") and c["text"] != "못 냄"
    }


def meanings(observations: list[dict]) -> dict[str, str]:
    """답 쓰기에 알려 줄 참조의 뜻 (숫자 값은 빼고 이름 · 지역 · 시점 · 계산 결과인지 재료인지).
    Sonnet 이 참조를 다른 뜻으로 소개하지 않게 (12/08)"""
    out = {}
    for o in observations:
        calculation = o.get("calculation") or {}
        steps = {s.get("id") for s in calculation.get("steps") or []}
        inputs = set(calculation.get("inputs") or {})
        for r in o.get("results") or []:
            if o.get("tool") == "combine" or (steps and r.get("from") in steps):
                role = "계산 결과"
            elif steps and r.get("from") in inputs:
                role = "계산 재료"
            else:
                role = ""
            for c in r.get("cells") or []:
                if not (c.get("ref") and c.get("text") and c["text"] != "못 냄"):
                    continue
                name = " · ".join(dict.fromkeys(filter(None, (r.get("label"), c.get("where")))))
                out[c["ref"]] = f"{name} ({role})" if role else name
        if o.get("tool") == "combine":  # combine 의 입력 참조는 앞 조회의 값 → 계산 재료
            for ref in inputs:
                if ref in out and not out[ref].endswith(")"):
                    out[ref] += " (계산 재료)"
    return out


# 글에 써도 되는 숫자: 연도 · 시점, 나이, 참조의 뜻(이름 · 지역 · 시점)이나 질문에 있는 숫자
# ('1인 가구', '65세 이상', '최근 5년') — 통계 값 자체는 여전히 참조로만 (12/08)
AGE_SUFFIX = re.compile(r"\s*(?:세(?!대)|살)")


def _free_numbers(text: str) -> set[str]:
    return {m.group().replace(",", "") for m in NUMBER.finditer(text or "")}


def validate_draft(answer: str, facts: dict[str, str], allowed_text: str = "") -> list[str]:
    """참조는 문장 안에도, 한 줄에 혼자도 쓸 수 있다 (12/08: 한 줄 하나 규칙이 글을 딱딱하게 하고
    자주 걸려 비상 답으로 떨어졌다). 없는 참조 · 직접 쓴 통계 수치는 그대로 막는다"""
    refs = REFERENCE.findall(answer)
    errors = [f"없는 결과 참조 {ref}" for ref in dict.fromkeys(refs) if ref not in facts]
    if not refs:
        errors.append("통계 결과는 참조([[S1#1]] 같은 표시)로 넣어야 함")
    prose = REFERENCE.sub("", answer)
    free = _free_numbers(allowed_text)
    for m in NUMBER.finditer(prose):
        rest = prose[m.end() :]
        if TIME_SUFFIX.match(rest) or AGE_SUFFIX.match(rest) or m.group().replace(",", "") in free:
            continue
        errors.append("통계 수치와 계산식은 코드가 넣으므로 직접 적을 수 없음")
        break
    return errors


def render_draft(answer: str, facts: dict[str, str], short: dict[str, str] | None = None) -> str:
    """한 줄에 혼자 있는 참조는 긴 꼴(이름 · 지역 시점: 값), 문장 안의 참조는 값만"""
    short = short or {}
    lines = []
    for line in answer.splitlines():
        if REFERENCE_LINE.fullmatch(line):
            lines.append(REFERENCE.sub(lambda m: facts[m[1]], line))
        else:
            lines.append(REFERENCE.sub(lambda m: short.get(m[1]) or facts[m[1]], line))
    return "\n".join(lines)


def calculation_notes(observations: list[dict]) -> list[str]:
    notes = []
    for o in observations:
        calculation = o.get("calculation") or {}
        if o.get("tool") == "combine" and calculation:
            notes.append(f"{o['label']}: {o['how']}")
        elif calculation.get("steps") and o.get("status") == "answered":
            labels = {}
            for rid, item in calculation["inputs"].items():
                rows = item.get("cells") or []
                label = item.get("label") or rid
                labels[rid] = (
                    f"{label} ({rows[0]['text']})"
                    if len(rows) == 1 and not item.get("omitted") and rows[0].get("text")
                    else label
                )
            labels.update(
                {r["from"]: r["label"] for r in o.get("results") or [] if r["from"] not in labels}
            )
            for step in calculation["steps"]:
                op = step["op"]
                if op not in OP_LABELS or not step.get("in") or not step.get("has_value"):
                    continue
                names = OPERATORS.get(op, " · ").join(labels.get(rid, rid) for rid in step["in"])
                if (
                    op == "ratio"
                    and (scale := (step.get("resolved_args") or {}).get("scale", 100)) != 1
                ):
                    names += f" × {scale}"
                label = labels.setdefault(step["id"], f"{OP_LABELS[op]} 결과")
                notes.append(f"{label}: {names}")
    return list(dict.fromkeys(notes))
