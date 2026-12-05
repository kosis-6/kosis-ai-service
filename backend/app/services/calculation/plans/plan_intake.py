from __future__ import annotations

from typing import Any

from app.services.statistics import indicators

SEX = {"계": "계", "전체": "계", "남": "남", "남자": "남", "여": "여", "여자": "여"}


WHOLE_AGE = ("전체", "전체 연령", "모든 연령", "계")


def from_a(handoff: dict) -> dict:
    """질문 해석(A)이 넘긴 결과를 계획 채우기가 읽는 질문 조건과 지표 꾸러미로 바꾼다.

    조건마다 value 와 source(explicit · inherited · default)가 오며, 값은 parsed 로, 출처는 sources
    로 나눈다. numerator_age · denominator_age 는 지표 정의(예: 고령인구 비율의 65세 이상)라 연령
    조건(ages)으로 넘기지 않고 ratio_ages 에 따로 둔다. ages 로 넘기면 분자와 분모가 같은 연령으로
    걸러진다.

    Args:
        handoff: question · relation · resolved_question · operation · conditions ·
            missing_conditions 가 담긴 A 의 결과.

    Returns:
        question(해석한 질문), parsed, targets(지표 하나), sources, missing.
    """
    cond = handoff.get("conditions") or {}
    value = {
        k: (v.get("value") if isinstance(v, dict) and "value" in v else v) for k, v in cond.items()
    }
    sources = {
        k: v.get("source") for k, v in cond.items() if isinstance(v, dict) and v.get("source")
    }
    parsed: dict[str, Any] = {"sex": SEX.get(str(value.get("sex") or "계"), "계")}
    if name := value.get("indicator"):
        parsed["indicator"] = name
    parsed.update(_regions(value.get("region")))
    parsed.update(_years(value))
    if ages := _ages(value.get("age")):
        parsed["ages"] = ages
    ratio_ages = {k: _band(value[k]) for k in ("numerator_age", "denominator_age") if k in value}
    if ratio_ages:
        parsed["ratio_ages"] = ratio_ages
    if survey := value.get("survey"):
        parsed["asked"] = {"survey": survey}
    if op := handoff.get("operation"):
        parsed["operation"] = op
    question = handoff.get("resolved_question") or handoff.get("question") or ""
    return {
        "question": question,
        "parsed": parsed,
        "targets": [_target(name, question)] if name else [],
        "sources": sources,
        "missing": list(handoff.get("missing_conditions") or []),
    }


def _regions(v: Any) -> dict:
    if isinstance(v, dict) and v.get("level"):
        return {"regions": [], "level": v["level"]}
    if isinstance(v, str) and v:
        return {"regions": [v]}
    if isinstance(v, list):
        return {"regions": [str(x) for x in v if x]}
    return {"regions": []}


def _years(value: dict) -> dict:
    year = value.get("year")
    if isinstance(year, dict):
        return {"start_year": year.get("from"), "end_year": year.get("to")}
    out = {"year": year} if isinstance(year, int) else {}
    for k in ("start_year", "end_year"):
        if isinstance(value.get(k), int):
            out[k] = value[k]
    return out


def _band(v: Any) -> list | None:
    """{"min": 65, "max": null} → [65, None]. 전체 연령이면 None."""
    if isinstance(v, dict) and ("min" in v or "max" in v):
        return [v.get("min") or 0, v.get("max")]
    if isinstance(v, (list, tuple)) and len(v) == 2:
        return [v[0], v[1]]
    return None


def _ages(v: Any) -> list | None:
    if v is None or (isinstance(v, str) and v.strip() in WHOLE_AGE):
        return None
    band = _band(v)
    return [band] if band else None


def _target(name: str, question: str) -> dict:
    """지표 꾸러미 하나. 사전 지표면 dict 에 사전 이름을 담는다."""
    sp = indicators.spec(name)
    return {"span": name, "dict": sp["name"] if sp else None, "question": question}
