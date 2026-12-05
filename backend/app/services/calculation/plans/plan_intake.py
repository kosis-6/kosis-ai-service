from __future__ import annotations

from typing import Any

from app.services.statistics import indicators

SEX = {"계": "계", "전체": "계", "남": "남", "남자": "남", "여": "여", "여자": "여"}


WHOLE_AGE = ("전체", "전체 연령", "모든 연령", "계")


AGE_SHARE = "연령대 인구 비율"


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
    targets = [_target(name, question)] if name else []
    if targets and not targets[0]["dict"] and (band := _age_share(name, ratio_ages)):
        targets[0]["dict"] = AGE_SHARE
        parsed["ages"] = [band]
    return {
        "question": question,
        "parsed": parsed,
        "targets": targets,
        "sources": sources,
        "missing": list(handoff.get("missing_conditions") or []),
    }


def _age_share(name: str, ratio_ages: dict) -> list | None:
    """사전에 없는 'N세 이상 인구 비율'이면 사전의 연령대 인구 비율로 낼 연령 구간.

    분자가 연령 구간이고 분모가 전체 연령인 인구 비율만 해당한다. '1인 가구 중 70세 이상 비율'처럼
    인구가 아닌 것은 None (검색으로 찾는다).
    """
    num = ratio_ages.get("numerator_age")
    whole = "denominator_age" in ratio_ages and ratio_ages["denominator_age"] is None
    return num if num and whole and "인구" in name else None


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


def single_plan(intake: dict) -> dict | None:
    """값 하나만 묻는 질문의 계획 (조회 한 단계). 복합 질문의 계획과 같은 모양이다.

    단계가 하나뿐이라 LLM 이 짤 것이 없으므로 코드로 만든다. 지역이 없으면 그 단위의 모든 지역
    ("all"), 해가 없으면 최신("latest")을 조회한다.

    Args:
        intake: from_a 의 결과.

    Returns:
        steps · answer 가 담긴 계획. 지표가 없거나 A 가 빠진 조건을 알렸으면 None.
    """
    if not intake.get("targets") or intake.get("missing"):
        return None
    parsed = intake.get("parsed") or {}
    step: dict[str, Any] = {
        "op": "get",
        "indicator": 0,
        "regions": parsed.get("regions") or "all",
        "years": _year_list(parsed),
    }
    if parsed.get("sex") and parsed["sex"] != "계":
        step["sex"] = parsed["sex"]
    return {"steps": [step], "answer": {"step": 0}}


def _year_list(parsed: dict) -> list[str]:
    """2024 → ["2024"], 2020~2022 → ["2020", "2021", "2022"], 없으면 ["latest"]."""
    if isinstance(parsed.get("year"), int):
        return [str(parsed["year"])]
    lo, hi = parsed.get("start_year"), parsed.get("end_year")
    if isinstance(lo, int) and isinstance(hi, int) and lo <= hi:
        return [str(y) for y in range(lo, hi + 1)]
    one = lo if isinstance(lo, int) else hi
    return [str(one)] if isinstance(one, int) else ["latest"]


def ask_back(intake: dict) -> dict | None:
    """A 가 빠진 조건(missing_conditions)을 알렸으면 계획을 만들지 않고 A 에 돌려줄 결과.

    빠진 조건을 기본값(모든 지역 · 최신 해)으로 채워 답하면 사용자가 묻지 않은 답이 나가므로,
    B 는 계획을 만들지 않고 A 가 되묻게 한다.

    Args:
        intake: from_a 의 결과.

    Returns:
        status ask_back 과 빠진 조건 목록. 빠진 조건이 없으면 None (계획을 만들어도 된다).
    """
    if not intake.get("missing"):
        return None
    return {
        "status": "ask_back",
        "missing": list(intake["missing"]),
        "question": intake["question"],
    }
