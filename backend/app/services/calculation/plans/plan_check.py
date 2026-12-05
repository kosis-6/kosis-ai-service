from __future__ import annotations

import re
from typing import Any

from app.core.stats_db import StatsNotLoadedError
from app.services.calculation.plans import plan_validation
from app.services.statistics import indicators, lookup
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.columns import dynamic_selection

RETRY = ("not_candidate", "no_item", "no_code")


REASON = {
    "not_candidate": "no_table",
    "no_item": "no_table",
    "no_code": "category_unsupported",
    "region_level": "category_unsupported",
    "period": "period_unsupported",
}


FILTER_KEY = re.compile(r"c(\d+)_id")


DEFAULT_LEVEL = "시도"


def check_step(step: dict, target: dict, parsed: dict) -> list[dict]:
    """LLM 이 검색 후보에서 고른 get 단계의 표 · 칸 · 분류가 쓸 수 있는지 본다.

    Args:
        step: table · item · filters 가 채워진 get 단계.
        target: 그 단계의 지표 꾸러미 (candidates).
        parsed: 질문 조건 (level).

    Returns:
        틀린 점 목록. 하나마다 code(not_candidate · no_item · no_code · region_level · period)와
        why. 비면 써도 된다.
    """
    table = step.get("table")
    found = {c["tbl_id"]: c for c in target.get("candidates") or []}
    if table not in found:
        return [_problem("not_candidate", f"표 {table} 는 후보 목록에 없음")]
    try:
        dims, region_dim, level = dynamic_schema.schema(table)
    except StatsNotLoadedError:
        return [_problem("not_candidate", f"표 {table} 의 수치가 적재되지 않음")]
    by_no = {d.no: d for d in dims}
    out = []
    item = step.get("item")
    items = by_no[0].codes if 0 in by_no else {}
    missing = [str(c) for c in codes_of(item) if str(c) not in items]
    if missing or not codes_of(item):
        shown = ", ".join(missing) or "(비어 있음)"
        out.append(_problem("no_item", f"표 {table} 에 칸 {shown} 가 없음"))
    for key, code in (step.get("filters") or {}).items():
        out += _filter_problems(table, key, code, by_no, region_dim)
    if not out:
        out += _overlap_problems(step, by_no, region_dim)
    if not out:
        out += _age_problems(step.get("filters") or {}, by_no, parsed.get("ages"))
    asked = asked_level(step, parsed)
    if lookup.LEVELS.get(level, 0) < lookup.LEVELS.get(asked, 0):
        out.append(
            _problem("region_level", f"표 {table} 는 {level} 단위까지만 있음 ({asked} 물음)")
        )
    lo, hi = found[table].get("start_year"), found[table].get("end_year")
    if outside := years_outside(step, lo, hi):
        out.append(
            _problem("period", f"표 {table} 는 {lo}~{hi}년만 있음 ({', '.join(outside)} 물음)")
        )
    return out


def reason_of(problems: list[dict]) -> str | None:
    """틀린 점에 맞는 못 하는 까닭 (period_unsupported · category_unsupported · no_table)."""
    order = ("period", "region_level", "no_code", "no_item", "not_candidate")
    codes = {p["code"] for p in problems}
    return next((REASON[c] for c in order if c in codes), None)


def retryable(problems: list[dict]) -> bool:
    """LLM 이 잘못 적은 것만 있어 다시 물을 만한지 본다.

    지역 단위 · 기간은 후보를 LLM 에게 보이기 전에 걸러내므로 다시 물어도 나아지지 않는다.
    """
    return bool(problems) and all(p["code"] in RETRY for p in problems)


def _problem(code: str, why: str) -> dict:
    return {"code": code, "why": why}


def _filter_problems(
    table: str, key: str, code: Any, by_no: dict[int, Any], region_dim: int | None
) -> list[dict]:
    m = FILTER_KEY.fullmatch(str(key))
    if m is None or (no := int(m.group(1))) not in by_no:
        return [_problem("no_code", f"표 {table} 에 분류 {key} 가 없음")]
    if no == region_dim:
        return [_problem("no_code", f"{key} 는 지역 분류라 고르지 않음")]
    missing = [str(c) for c in codes_of(code) if str(c) not in by_no[no].codes]
    if missing or not codes_of(code):
        shown = ", ".join(missing) or "(비어 있음)"
        return [_problem("no_code", f"표 {table} 의 {key} 에 코드 {shown} 가 없음")]
    return []


def _overlap_problems(step: dict, by_no: dict[int, Any], region_dim: int | None) -> list[dict]:
    """한 분류에서 코드를 여럿 골랐을 때 합계 코드와 그 안에 든 코드를 함께 골랐는지 본다.

    '단일-계'와 '단일-개'를 함께 고르면 단일-개 값이 두 번 더해진다. 연령 분류는 _age_problems 가
    구간으로 따로 본다.
    """
    for no, d in by_no.items():
        if no == region_dim or (no and d.is_age()):
            continue
        chosen = codes_of(step.get("item") if no == 0 else (step.get("filters") or {}).get(d.col))
        if len(chosen) < 2:
            continue
        codes = list(dict.fromkeys(map(str, chosen)))
        if pair := overlap(d, codes):
            outer, inner = (f"{c} {d.codes[c]}" for c in pair)
            return [_problem("no_code", f"{d.col} 의 {outer} 에 {inner} 가 들어 있어 두 번 더해짐")]
        if len(codes) > 1 and any(dynamic_selection.is_subtotal(d.codes[c]) for c in codes):
            return [
                _problem(
                    "no_code",
                    f"{d.col} 합계·소계와 다른 칸의 포함 관계가 확인되지 않음. "
                    "조건과 일치하는 합계 하나 또는 서로 겹치지 않는 세부 칸만 골라야 함",
                )
            ]
    return []


def overlap(d: dynamic_schema.Dim, codes: list[str]) -> tuple[str, str] | None:
    """고른 코드 가운데 다른 코드를 담은 합계 코드와 담긴 코드 한 쌍. 없으면 None.

    분류 전체의 합계 코드는 모든 코드를 담는다. '단일-계'처럼 이름 끝이 계 · 합계 · 소계인 코드는
    이름 앞부분('단일')이 같은 코드('단일-개')를 담는다고 본다. 이름으로 알 수 없는 포함 관계
    ('반려동물보유가구-계'와 '단일-개')는 잡지 못한다.
    """
    total = d.total()
    for c in codes:
        others = [o for o in codes if o != c]
        if c == total and others:
            return c, others[0]
        name = d.codes[c].strip()
        if not dynamic_selection.is_subtotal(name):
            continue
        head = dynamic_selection.TOTAL_TAIL.sub("", name).strip()
        for o in others:
            if head and d.codes[o].strip().startswith(head):
                return c, o
    return None


def codes_of(code: Any) -> list:
    """필터 값의 코드 목록 (코드 하나 또는 목록)."""
    return list(code) if isinstance(code, (list, tuple)) else [code]


def band_codes(d: dynamic_schema.Dim, ages: list | None) -> list[str]:
    """연령 분류에서 물은 연령 구간 안에 드는 코드들 (위가 열린 구간이면 'N세 이상' 코드까지)."""
    if not ages:
        return []
    lo, hi = ages[0][0] or 0, ages[0][1]
    out = []
    for c, n in d.codes.items():
        band = lookup.parse_age(n)
        if not band or band[0] < lo:
            continue
        if (band[1] is None and hi is None) or (
            band[1] is not None and (hi is None or band[1] <= hi)
        ):
            out.append(c)
    return out


def _age_problems(filters: dict, by_no: dict[int, Any], ages: list | None) -> list[dict]:
    """고른 연령 코드가 요청 구간을 넘지 않고, 빈 곳이나 겹침 없이 덮는지 확인한다."""
    if not ages:
        return []
    lo, hi = ages[0][0] or 0, ages[0][1]
    for no, d in by_no.items():
        if not no or not d.is_age():
            continue
        key = d.col
        allowed = band_codes(d, ages)
        selected = [str(code) for code in codes_of(filters.get(key, []))]
        if outside := [code for code in selected if code not in allowed]:
            codes = ", ".join(outside)
            return [
                _problem("no_code", f"{key} 코드 {codes}는 요청한 연령 구간을 벗어나거나 합계임")
            ]
        bands = sorted((lookup.parse_age(d.codes[code]) for code in selected), key=lambda b: b[0])
        end = lo - 1
        has_gap = False
        for start, stop in bands:
            if end is None or start <= end:
                return [_problem("no_code", f"{key}의 연령 코드가 겹침")]
            has_gap |= start != end + 1
            end = stop
        if has_gap or end != hi:
            span = f"{lo}세 이상" if hi is None else f"{lo}~{hi}세"
            options = ", ".join(allowed) or "없음"
            why = f"{span}를 빈 구간 없이 덮는 코드를 골라야 함 ({key} 후보: {options})"
            return [_problem("no_code", why)]
    return []


def asked_level(step: dict, parsed: dict) -> str:
    """get 단계가 묻는 지역 단위. 지역이 모든 지역이면 질문 조건의 단위."""
    regions = step.get("regions", "all")
    if not isinstance(regions, list) or not regions:
        return parsed.get("level") or DEFAULT_LEVEL
    levels = []
    for name in regions:
        reg = indicators.resolve_region(name, None, sigungu=True)
        if reg.get("status") == "ok":
            levels.append(lookup.REGION_LEVEL.get(reg.get("kind"), "시군구"))
    return max(levels, key=lookup.LEVELS.get, default=DEFAULT_LEVEL)


def years_outside(step: dict, lo: Any, hi: Any) -> list[str]:
    """get 단계가 묻는 해 가운데 lo~hi 밖의 해. 기간을 모르면 빈 목록."""
    if not (isinstance(lo, int) and isinstance(hi, int)):
        return []
    try:
        years = plan_validation.expand_years([str(y) for y in step.get("years") or []])
    except ValueError:
        return []
    return [y for y in years if y.isdigit() and not lo <= int(y) <= hi]
