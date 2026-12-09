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


def values(observations: list[dict]) -> dict[str, str]:
    """문장 안의 참조에 넣을 짧은 꼴(값과 단위만)을 만든다.

    Args:
        observations: 조회 · 계산 도구 결과.

    Returns:
        참조 → '2,997,522가구' 같은 값. 한 줄에 혼자 있는 참조의 긴 꼴은 ``statements``가 만든다.
    """
    return {
        c["ref"]: c["text"]
        for o in observations
        for r in o.get("results") or []
        for c in r.get("cells") or []
        if c.get("ref") and c.get("text") and c["text"] != "못 냄"
    }


def meanings(observations: list[dict]) -> dict[str, str]:
    """답 쓰기에 알려 줄 참조의 뜻을 만든다.

    숫자 값은 빼고 이름 · 지역 · 시점과 계산 결과인지 재료인지만 적어, 답 쓰기가 참조를 다른
    항목의 값처럼 소개하지 않게 한다. combine 의 입력 참조는 앞 조회의 값이라 계산 재료로 적는다.

    Args:
        observations: 조회 · 계산 도구 결과.

    Returns:
        참조 → '개 또는 고양이를 키우는 가구 · 전국 2020 (계산 결과)' 같은 뜻.
    """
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
        if o.get("tool") == "combine":
            for ref in inputs:
                if ref in out and not out[ref].endswith(")"):
                    out[ref] += " (계산 재료)"
    return out


AGE_SUFFIX = re.compile(r"\s*(?:세(?!대)|살)")
NUMBER_UNIT = re.compile(r"\s*([가-힣A-Za-z%])?")


def _number_key(text: str, match: re.Match[str]) -> tuple[str, str]:
    """숫자와 그 뒤 첫 단위 글자를 짝으로 만든다.

    Args:
        text: 숫자가 들어 있는 글.
        match: ``NUMBER``로 찾은 숫자.

    Returns:
        쉼표를 뺀 숫자와, 뒤 첫 글자가 한글 · 영문 · %이면 그 글자(아니면 빈 문자열)의 짝.
    """
    unit = NUMBER_UNIT.match(text, match.end())
    return match.group().replace(",", ""), (unit[1] if unit and unit[1] else "")


def _free_numbers(text: str) -> set[tuple[str, str]]:
    """질문과 참조의 뜻에 나온 숫자를 단위 글자와 함께 모은다.

    '1인 가구'의 1은 '1인'으로만 허용하고, 같은 1을 '1%p'처럼 다른 단위로 쓰면 막기 위해
    숫자만이 아니라 뒤 글자까지 짝으로 본다.

    Args:
        text: 질문과 참조의 뜻을 이은 글.

    Returns:
        ``_number_key`` 짝의 집합.
    """
    text = text or ""
    return {_number_key(text, m) for m in NUMBER.finditer(text)}


def validate_draft(answer: str, facts: dict[str, str], allowed_text: str = "") -> list[str]:
    """답 초안의 결과 참조와 직접 쓴 숫자를 검사한다.

    참조는 문장 안에도, 한 줄에 혼자도 쓸 수 있다. 통계 값은 참조로만 넣어야 하므로 직접 쓸 수
    있는 숫자는 연도 · 시점, 나이, 그리고 질문이나 참조의 뜻에 같은 단위로 나온 숫자('1인 가구',
    '하위 3곳')뿐이다.

    Args:
        answer: 답 쓰기가 낸 초안.
        facts: 참조 → 긴 꼴 문장.
        allowed_text: 질문과 참조의 뜻을 이은 글.

    Returns:
        다시 쓰게 할 이유 목록. 비어 있으면 통과.
    """
    refs = REFERENCE.findall(answer)
    errors = [f"없는 결과 참조 {ref}" for ref in dict.fromkeys(refs) if ref not in facts]
    if not refs:
        errors.append("통계 결과는 참조([[S1#1]] 같은 표시)로 넣어야 함")
    prose = REFERENCE.sub("", answer)
    free = _free_numbers(allowed_text)
    for m in NUMBER.finditer(prose):
        rest = prose[m.end() :]
        if TIME_SUFFIX.match(rest) or AGE_SUFFIX.match(rest) or _number_key(prose, m) in free:
            continue
        errors.append("통계 수치와 계산식은 코드가 넣으므로 직접 적을 수 없음")
        break
    return errors


def render_draft(answer: str, facts: dict[str, str], short: dict[str, str] | None = None) -> str:
    """참조를 실제 값으로 채운다.

    한 줄에 혼자 있는 참조는 긴 꼴(이름 · 지역 시점: 값)로, 문장 안의 참조는 값만 넣는다.

    Args:
        answer: 검사를 통과한 초안.
        facts: 참조 → 긴 꼴 문장.
        short: 참조 → 값만 있는 짧은 꼴. 없는 참조는 긴 꼴을 쓴다.

    Returns:
        참조를 채운 답.
    """
    short = short or {}
    lines = []
    for line in answer.splitlines():
        if REFERENCE_LINE.fullmatch(line):
            lines.append(REFERENCE.sub(lambda m: facts[m[1]], line))
        else:
            lines.append(REFERENCE.sub(lambda m: short.get(m[1]) or facts[m[1]], line))
    return "\n".join(lines)
