from __future__ import annotations

import re
from typing import Any

from app.core.stats_db import StatsNotLoadedError
from app.services.calculation.plans import plan_validation
from app.services.statistics import indicators
from app.services.statistics.queries import lookup_precheck, lookup_prepare
from app.services.table_binding.dynamic import dynamic_schema

UNIT_TAIL = re.compile(r"\(([^()]+)\)\s*$")

DEFAULT_LEVEL = "시도"


def bind_plan(plan: dict, targets: list[dict], parsed: dict) -> tuple[dict, list[dict]]:
    """계획의 get 단계마다 쓸 사전 표와 칸을 채운다.

    지표 번호만 적힌 get 단계에 table · item · filters · age_codes 를 더한다. latest · 구간으로
    적힌 해는 실제 해로 풀어 resolved_years 에 담는다. 인구 지표(총인구 · 고령인구 비율 등)는
    칸 하나가 아니라 기존 인구 계산으로 내므로 population 에 지표 이름을 담는다. 사전으로 안 되는
    단계는 표를 채우지 않고 bind 에 검색으로 넘기는 까닭을 남긴다. 원래 키는 그대로 두므로 지금
    실행 경로도 그대로 돈다.

    Args:
        plan: steps 와 answer 가 담긴 계획.
        targets: 계획의 지표 번호가 가리키는 지표 꾸러미 (span · dict · conditions).
        parsed: 질문 조건 (sex · ages · level · asked).

    Returns:
        표를 채운 새 계획과 get 단계마다의 기록.
    """
    steps = [dict(s) for s in plan.get("steps") or []]
    log = []
    for i, s in enumerate(steps):
        if s.get("op") != "get":
            continue
        target = _target(targets, s.get("indicator"))
        r, years = _bind_step(s, target, parsed)
        s["bind"] = {"route": r.route, **({"reason": r.reason} if r.reason else {})}
        s["label"] = _label(target)
        if unit := _unit(target):
            s["unit"] = unit
        if r.spans:
            s["bind"]["spans"] = r.spans
        if years and (r.table or r.route == "dict_population"):
            s["resolved_years"] = years
        if r.route == "dict_population":
            s["population"] = target.get("dict")
            if ages := parsed.get("ages"):
                s["ages"] = [list(a) for a in ages]
        if r.table:
            s.update(table=r.table, item=r.item)
            if filters := (r.source or {}).get("filters"):
                s["filters"] = dict(filters)
            if r.age_codes:
                s["age_codes"] = list(r.age_codes)
                s["age_dim"] = (r.source or {}).get("age_dim")
            if ratio := _ratio(r.source or {}, target.get("dict")):
                s["ratio"] = ratio
        log.append({"step": i, "indicator": _label(target), **s["bind"], "table": r.table})
    return {**plan, "steps": steps}, log


def _target(targets: list[dict], ind: Any) -> dict:
    if isinstance(ind, int) and 0 <= ind < len(targets):
        return targets[ind]
    return {}


def _ratio(src: dict, name: str | None = None) -> dict | None:
    """사전 출처가 두 칸을 나눠 내는 비율이면 분모 칸 · 필터 · 배율을 모은다.

    값은 item 칸(분자) ÷ den_item 칸(분모) × scale 이다 (lookup_cells._fetch 와 같은 계산).
    분자 · 분모 이름은 사전에 적힌 이름, 없으면 지표 계산식에서 읽는다. 분자 · 분모의 단위는 사전의
    operand_unit, 없으면 표의 분자 칸 이름 끝 괄호에서 읽는다.
    """
    if not src.get("den_item_id"):
        return None
    out = {
        "den_item": src["den_item_id"],
        "den_filters": dict(src.get("den_filters") or src.get("filters") or {}),
        "scale": src.get("den_scale") or 100,
    }
    num, den = _formula_names(name)
    labels = {"num_label": src.get("num_label") or num, "den_label": src.get("den_label") or den}
    out.update({k: v for k, v in labels.items() if v})
    if unit := src.get("operand_unit") or _item_unit(src):
        out["part_unit"] = unit
    return out


def _formula_names(name: str | None) -> tuple[str | None, str | None]:
    if not name:
        return None, None
    formula = (indicators.INDICATORS.get(name) or {}).get("formula")
    formula = formula or (indicators.spec(name) or {}).get("formula")
    return lookup_prepare._formula_names(formula)


def _item_unit(src: dict) -> str | None:
    item = src.get("item_id")
    if not isinstance(item, str):
        return None
    try:
        dims, _, _ = dynamic_schema.schema(src["table"])
    except StatsNotLoadedError:
        return None
    names = next((d.codes for d in dims if d.no == 0), {})
    m = UNIT_TAIL.search(names.get(item) or "")
    return m.group(1).strip() if m else None


def _unit(target: dict) -> str | None:
    """사전 지표의 단위 (사전에 없으면 None)."""
    sp = indicators.spec(target.get("dict") or "") if target.get("dict") else None
    return (sp or {}).get("unit") or None


YEARS = re.compile(r"\d{4}\s*년?(\s*[~∼-]\s*\d{4}\s*년?)?(\s*(부터|까지|대비|의))?")


def _label(target: dict) -> str | None:
    """조회의 이름표. 지표 이름이 비었으면 통계표 찾기가 그 지표에 붙인 질문 문장을 쓴다."""
    if name := target.get("span") or target.get("dict"):
        return name
    return bare_label(target.get("question") or "") or None


def bare_label(text: str) -> str:
    """질문 문장에서 연도 · 지역을 뺀 이름표 (둘은 handoff 의 common 에 따로 있다).

    '2023년 서울 혼인 지속기간 20년 이상 이혼 건수' → '혼인 지속기간 20년 이상 이혼 건수'
    """
    for start, end, _ in sorted(indicators.region_mentions(text), reverse=True):
        text = text[:start] + re.sub(r"^\s*의\s", " ", text[end:])
    text = YEARS.sub(" ", text)
    return " ".join(text.split())


def _bind_step(
    s: dict, target: dict, parsed: dict
) -> tuple[lookup_precheck.Precheck, list[int] | None]:
    """사전 확인 결과와 조회할 해 목록 (latest · 구간을 실제 해로 푼 것)."""
    name = target.get("dict")
    if not name:
        return lookup_precheck.Precheck("search", "not_in_dict"), None
    asked = parsed.get("asked") or {}
    regs = s.get("regions", "all")
    names, level = (regs, None) if isinstance(regs, list) else ([], _level(parsed))
    kw = {
        "sex": s.get("sex") or parsed.get("sex") or "계",
        "ages": parsed.get("ages"),
        "survey": asked.get("survey"),
        "survey_missing": asked.get("survey_missing"),
        "level": level,
    }
    years = plan_validation.expand_years([str(y) for y in s.get("years") or ["latest"]])
    latest = None
    if any(y.startswith("latest") for y in years):
        first = lookup_precheck.precheck(name, names, None, None, **kw)
        if first.route == "dict_population":
            latest = indicators.latest_year(names, kw["sex"])
        elif first.year is None:
            return first, None
        else:
            latest = first.year
    ints = [_year(y, latest) for y in years]
    return lookup_precheck.precheck(name, names, min(ints), max(ints), **kw), ints


def _level(parsed: dict) -> str:
    return parsed.get("level") or DEFAULT_LEVEL


def _year(expr: str, latest: int | None) -> int:
    """'2024' · 'latest' · 'latest-3' 을 해로 바꾼다."""
    if expr == "latest":
        return int(latest)
    if expr.startswith("latest-"):
        return int(latest) - int(expr.split("-", 1)[1])
    return int(expr)
