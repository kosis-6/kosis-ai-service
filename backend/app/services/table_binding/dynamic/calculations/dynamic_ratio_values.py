"""비율과 평균 계산에 필요한 통계표의 셀과 집계를 조회한다."""

from __future__ import annotations

import re

from app.services.memory_cache import MISSING, MemoryCache
from app.services.statistics import lookup, partial_table
from app.services.table_binding import band, dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.columns import dynamic_selection


def _leaves_overlap(src: dict, d: dynamic_schema.Dim, tbl_nm: str) -> str | None:
    """한 낱말을 가진 끝 칸들을 더해도 되는가: 끝 칸 전부의 합이 이 분류의 합계를 넘지 않아야
    끝 칸끼리 겹치지 않는다 (복수응답처럼 한 대상이 여러 칸에 들어가면 넘는다).
    합계 칸이 없으면 확인할 수 없어 더하지 않는다"""
    counted = dynamic_schema._norm(table_subject(tbl_nm))
    whole = d.total() or next(
        (
            c
            for c, n in d.codes.items()
            if dynamic_selection.is_subtotal(n)
            and dynamic_schema.TOTAL_SUFFIX.sub("", dynamic_schema._norm(n)) == counted
        ),
        None,
    )
    if whole is None:
        return f"{d.name}의 칸을 더해도 되는지 확인할 합계 칸이 없음"
    if dynamic_indicator.part_within_whole(src, d.col, dynamic_selection._leaf_codes(d), whole):
        return f"{d.name}의 칸이 서로 겹쳐 더할 수 없음"
    return None


def table_subject(tbl_nm: str) -> str:
    """표가 세는 대상 ('거처의종류별/반려동물보유유형별가구-시도' → '가구')"""
    return re.sub(r"\(.*$|-[^-]*$", "", (tbl_nm or "").split("별")[-1]).strip()


def _measure_item(
    d: dynamic_schema.Dim, plan: dynamic_schema.Plan, parsed: dict, src: dict
) -> str | None:
    """항목 축 구간('35-39세' · '40-44세')의 전체. 합계 표시('-계')가 없는 항목 축의 비율 분모.
    물은 측정과 이름이 같은 항목 칸('출생아 수' → '출생아수(명)')이 먼저고, 없으면 구간 칸이 아닌
    칸 가운데 구간 칸을 모두 품는 칸(값으로 확인)이 하나뿐일 때 그 칸"""
    if d.no != 0 or 0 not in plan.bands:
        return None
    said = {dynamic_schema._norm(x) for x in (parsed.get("indicator"), parsed.get("term")) if x}
    inside = list(plan.bands[0][0])
    others = [c for c in d.codes if c not in inside]
    named = [
        c
        for c in others
        if dynamic_schema._norm(
            dynamic_schema.UNIT_TAIL.sub("", dynamic_selection._label_name(d.codes[c]))
        )
        in said
    ]
    if named:
        return named[0]
    holds = [
        c
        for c in others
        if band.parse_label(d.codes[c]) is None
        and not dynamic_selection.is_subtotal(d.codes[c])
        and dynamic_indicator.part_within_whole(src, d.col, inside, c) is None
    ]
    return holds[0] if len(holds) == 1 else None


def _item_whole(d: dynamic_schema.Dim, tbl_nm: str) -> str | None:
    if d.no != 0 or not tbl_nm:
        return None
    code, name = next(iter(d.codes.items()), (None, ""))
    for n in {
        dynamic_schema._norm(name),
        dynamic_schema._norm(dynamic_selection._label_name(name)),
    }:
        if len(n) >= 4 and n in dynamic_schema._norm(tbl_nm):
            return code
    marked = [
        c
        for c, n in d.codes.items()
        if dynamic_schema.TOTAL_SUFFIX.search(dynamic_schema._norm(n)) and "-" in n
    ]
    return code if marked == [code] else None


# 평균 값을 묻는 말 ('평균 연령'). '전국 평균보다 많은'처럼 견줄 기준으로 쓴 평균은 아니다
AVERAGE_ASK = re.compile(r"평균(?!\s*(?:보다|이상|이하|미만|초과|대비|치|과|와|을|를|에|의))")


PER_AVERAGE = re.compile(
    r"(가구|세대)\s*당\s*(평균\s*)?(가구원|세대원)|평균\s*(가구원|세대원)\s*수"
)


MEMBER_CELL = re.compile(r"^(.*?)_?(가구원|세대원)(_?계)?$")


# 표가 평균을 공표한 칸 ('가구당 평균인원수'): 나누지 않고 그 칸을 쓴다
PUBLISHED_AVERAGE = re.compile(r"^(가구|세대)당평균(인원수|가구원수|세대원수)$")


def _per_average(
    tbl_id: str, dims: list[dynamic_schema.Dim], region_dim: int | None, level: str
) -> dict | None:
    names = {re.sub(r"\s", "", n): c for c, n in dims[0].codes.items()}
    filters = {}
    for d in dims:
        if d.no in (0, region_dim):
            continue
        if not (code := d.total()):
            return None
        filters[d.col] = code
    if published := next((n for n in names if PUBLISHED_AVERAGE.match(n)), None):
        unit = PUBLISHED_AVERAGE.match(published)[1]
        src = {"table": tbl_id, "level": level, "item_id": names[published]}
        if level == "전국":
            src["national_only"] = True
        if filters:
            src["filters"] = filters
        return {
            "name": f"{unit}당 평균 {unit}원 수",
            "unit": "명",
            "kind": "value",
            "method": "lookup",
            "dynamic": True,
            "note": dynamic_schema.NOTE,
            "formula": f"KOSIS 공표 값 (항목 {dims[0].codes[names[published]]})",
            "cells": f"항목 {dims[0].codes[names[published]]}",
            "sources": [src],
            "fixed": {"sex": "계"},
        }
    pair = None
    for name, code in names.items():
        m = MEMBER_CELL.match(name)
        if not m:
            continue
        prefix = m[1].rstrip("_")
        household = "가구" if m[2] == "가구원" else "세대"
        den = names.get(f"{prefix}_{household}" if prefix else household)
        if den is None and prefix.endswith(household):
            den = names.get(prefix)
        if den is None and not prefix:
            den = names.get(f"일반{household}")  # '가구원' ÷ '일반가구' (일반가구 표)
        if den and (pair is None or prefix.startswith("일반")):
            pair = (code, den, dims[0].codes[code], dims[0].codes[den])
    if pair is None:
        return None
    num, den, num_nm, den_nm = pair
    num_nm, den_nm = num_nm.replace("_", " "), den_nm.replace("_", " ")
    src = {"table": tbl_id, "level": level, "item_id": num, "den_item_id": den, "den_scale": 1}
    if level == "전국":
        src["national_only"] = True
    if filters:
        src["filters"] = filters
        src["den_filters"] = filters
    member = "가구원" if "가구원" in num_nm else "세대원"
    return {
        "name": f"{'가구' if member == '가구원' else '세대'}당 평균 {member} 수",
        "unit": "명",
        "kind": "value",
        "method": "lookup",
        "dynamic": True,
        "note": dynamic_schema.NOTE,
        "formula": f"{num_nm} ÷ {den_nm}",
        "cells": f"항목 {num_nm} ÷ {den_nm}",
        "sources": [src],
        "fixed": {"sex": "계"},
    }


def _merged_age_bands(bands):
    merged = []
    for lo, hi in sorted(bands, key=lambda band: band[0]):
        if not merged or (merged[-1][1] is not None and lo > merged[-1][1] + 1):
            merged.append((lo, hi))
        else:
            start, end = merged[-1]
            merged[-1] = (start, None if end is None or hi is None else max(end, hi))
    return merged


def _age_intersection(parts, population):
    bands = []
    for part_lo, part_hi in parts:
        for pop_lo, pop_hi in population:
            start = max(part_lo, pop_lo)
            ends = [hi for hi in (part_hi, pop_hi) if hi is not None]
            end = min(ends) if ends else None
            if end is None or start <= end:
                bands.append((start, end))
    return _merged_age_bands(bands)


CHECKS = MemoryCache("dynamic_checks", maxsize=1024, ttl=86400)


def _rounding_slack(num: float, den: float, cells: int, summed: int) -> float:
    """더한 칸의 합이 합계를 넘어도 되는 크기. 가중값으로 낸 표본 조사의 건수는 칸마다 따로 반올림해
    값 하나가 0.5까지 어긋난다 (6칸과 합계면 3.5). 소수 값은 반올림 단위를 몰라 0.5만 둔다"""
    if cells > 1 and float(num).is_integer() and float(den).is_integer():
        return 0.5 * max(summed, cells + 1)
    return 0.5


def part_within_whole(src: dict, col: str, num: list[str], den: str | list[str]) -> str | None:
    if partial_table.active(src["table"]) is not None:
        return partial_table.CHECK_REASON
    fixed = {k: v for k, v in (src.get("filters") or {}).items() if k != col}
    if src.get("age_dim") and f"{src['age_dim']}_id" != col:
        fixed[f"{src['age_dim']}_id"] = src["age_total"]
    item = None if col == "item_id" else src["item_id"]
    fixed_key = tuple((k, tuple(v) if isinstance(v, list) else v) for k, v in sorted(fixed.items()))
    den_key = (den,) if isinstance(den, str) else tuple(den)
    key = (src["table"], col, tuple(num), den_key, fixed_key, str(item))
    cached = CHECKS.get(key)
    if cached is not MISSING:
        return cached
    pairs = [
        (n, d, sum(summed))
        for n, d, *summed in dynamic_indicator._part_rows(src["table"], col, num, den, fixed, item)
        if n is not None and d is not None
    ]
    if not pairs:
        why = "분자·분모 값이 함께 있는 칸이 없음"
    else:
        bad = sum(
            1
            for n, d, summed in pairs
            if n > d + max(_rounding_slack(n, d, len(num), summed), abs(d) * 1e-6)
        )
        why = (
            f"분자가 분모보다 큰 지역·연도가 {bad}곳 (분자·분모 관계가 맞지 않음)" if bad else None
        )
    CHECKS.set(key, why)
    return why


def _part_rows(tbl_id, col, num, den, fixed, item) -> list[tuple]:
    """지역·연도마다 (분자 합, 분모 합, 더한 값의 수)"""
    dim_no = lookup._dim_no(col)
    column = "v.item_key" if dim_no == 0 else f"v.c{dim_no}"
    known = lookup._codes(tbl_id, dim_no)
    num_keys = [known[c][0] for c in num if c in known]
    den_codes = [den] if isinstance(den, str) else den
    if not num_keys or not den_codes or any(code not in known for code in den_codes):
        return []
    den_keys = [known[code][0] for code in den_codes]
    conds, params = [], []
    if item is not None:
        cond, keys = lookup._in("v.item_key", tbl_id, 0, [item])
        conds.append(cond)
        params += keys
    for fcol, val in fixed.items():
        n = lookup._dim_no(fcol)
        cond, keys = lookup._in(
            "v.item_key" if n == 0 else f"v.c{n}",
            tbl_id,
            n,
            val if isinstance(val, list) else [val],
        )
        conds.append(cond)
        params += keys
    region = lookup._region_dim(tbl_id)
    group = f"v.period, v.c{region}" if region else "v.period"
    marks = ", ".join("?" for _ in num_keys)
    den_marks = ", ".join("?" for _ in den_keys)
    rows = dynamic_indicator._rows(
        f"select sum(v.value) filter (where {column} in ({marks}))::float8 as num,"
        f" sum(v.value) filter (where {column} in ({den_marks}))::float8 as den,"
        f" count(v.value) filter (where {column} in ({marks}, {den_marks})) as summed"
        f" from stat_value v where v.tbl_key = ? and v.{lookup.YEARLY}"
        + "".join(f" and {c}" for c in conds)
        + f" group by {group}",
        [*num_keys, *den_keys, *num_keys, *den_keys, lookup._tbl_key(tbl_id), *params],
    )
    return [(r["num"], r["den"], r["summed"]) for r in rows]
