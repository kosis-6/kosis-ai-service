from __future__ import annotations

import math
import re
from decimal import Decimal
from statistics import median
from typing import Any

from app.services.calculation import plan_exec
from app.services.calculation.plans import plan_validation


def _round(v: float | None) -> float | None:
    return None if v is None else round(v, 2)


def _change_value(a: float | None, b: float | None, how: str) -> float | None:
    if a is None or b is None:
        return None
    if how == "diff":
        return _round(b - a)
    if how == "rate":
        return None if a == 0 else _round((b - a) / a * 100)
    return None if a == 0 else _round(b / a)


def change(
    t: plan_validation.Table, from_: str, to: str, how: str = "diff"
) -> plan_validation.Table:
    p0, p1 = plan_validation._resolve_period(t, from_), plan_validation._resolve_period(t, to)
    label = f"{p0}→{p1}"
    rows = {r: {label: _change_value(v.get(p0), v.get(p1), how)} for r, v in t.rows.items()}
    unit = {"diff": "%p" if t.unit == "%" else t.unit, "rate": "%", "ratio": "배"}[how]
    how_ko = {"diff": "변화", "rate": "증감률", "ratio": "배"}[how]
    out = plan_validation.Table(
        rows, t.indicator, unit, f"{t.label or t.indicator or ''} {how_ko}".strip()
    )
    out.meta["from_to"] = {r: (v.get(p0), v.get(p1)) for r, v in t.rows.items()}
    out.meta["from_to_unit"] = t.unit
    return out


def _combine_value(a: float | None, b: float | None, how: str, scale: float) -> float | None:
    if a is None or b is None:
        return None
    if how == "sum":
        return _round(a + b)
    if how == "ratio":
        return None if b == 0 else _round(a / b * scale)
    return _round(a - b)


TOTAL_CELL = re.compile(r"(?:^|\s)(?:계|합계|총계|소계|전체)$")


def _total_and_part(
    a: plan_validation.Table, b: plan_validation.Table
) -> tuple[plan_validation.Table, dict[str, str]] | None:
    """더하려는 두 값 중 한쪽이 다른 쪽을 포함하는 합계 칸인지 본다.

    항목이 같고 한 분류만 다르며 한쪽이 그 분류의 계 칸이면 이미 들어 있는 값이다. 표 ID가 달라도 칸
    구성이 같으면 같은 표로 본다.

    Returns:
        합계 쪽 표와 무엇을 뺐는지의 설명. 포함 관계가 아니면 None.
    """
    ca, cb = a.meta.get("cells") or {}, b.meta.get("cells") or {}
    if not ca.get("cells") or not cb.get("cells"):
        return None
    sa = {s.strip() for s in str(ca.get("cells") or "").split(",") if s.strip()}
    sb = {s.strip() for s in str(cb.get("cells") or "").split(",") if s.strip()}
    only_a, only_b = sa - sb, sb - sa
    if not sa & sb or len(only_a) != 1 or len(only_b) != 1:
        return None
    x, y = only_a.pop(), only_b.pop()
    dim_x, _, val_x = x.rpartition(" ")
    dim_y, _, val_y = y.rpartition(" ")
    if not dim_x or dim_x != dim_y:
        return None
    if TOTAL_CELL.search(x) and not TOTAL_CELL.search(y):
        return a, {"dim": dim_x, "total": val_x, "part": val_y}
    if TOTAL_CELL.search(y) and not TOTAL_CELL.search(x):
        return b, {"dim": dim_y, "total": val_y, "part": val_x}
    return None


def combine(
    a: plan_validation.Table,
    b: plan_validation.Table,
    how: str,
    scale: float = 1.0,
    *,
    rhs_factor: float | None = None,
) -> plan_validation.Table:
    """두 표를 같은 지역과 시점끼리 계산한다.

    한쪽이 시점 하나뿐이면 그 값을 모든 시점에 쓴다. 두 결과가 모두 값 하나이고 지역이 다르면 그 두
    값끼리 계산한다.
    """
    if how == "sum" and (found := _total_and_part(a, b)) is not None:
        whole, kept = found
        rows = {r: dict(v) for r, v in whole.rows.items()}
        out = plan_validation.Table(
            rows, whole.indicator, whole.unit, whole.label, order=whole.order
        )
        out.meta = {**whole.meta, "total_only": kept}
        return out
    regions = [r for r in a.regions() if r in b.rows]
    if not regions and len(a.rows) == 1 and len(b.rows) == 1:
        return _combine_scalars(a, b, how, scale)
    if not regions:
        raise plan_validation.PlanError("missing_data", None, "두 결과에 겹치는 지역이 없음")
    rows: dict[str, dict[str, float | None]] = {}
    larger: dict[str, str] = {}
    for r in regions:
        ra, rb = a.rows[r], b.rows[r]
        periods = [p for p in ra if p in rb] or (
            list(ra) if len(rb) == 1 else list(rb) if len(ra) == 1 else []
        )
        row: dict[str, float | None] = {}
        for p in periods:
            va = ra.get(p, next(iter(ra.values())) if len(ra) == 1 else None)
            vb = rb.get(p, next(iter(rb.values())) if len(rb) == 1 else None)
            if rhs_factor is not None and va is not None and vb is not None:
                row[p] = float(Decimal(str(va)) - Decimal(str(rhs_factor)) * Decimal(str(vb)))
            else:
                row[p] = _combine_value(va, vb, how, scale)
            if how == "which_larger" and va is not None and vb is not None:
                larger[r] = "a" if va > vb else "b" if vb > va else "같음"
        rows[r] = row
    if not any(v is not None for row in rows.values() for v in row.values()):
        raise plan_validation.PlanError("missing_data", None, "두 결과에 겹치는 시점이 없음")
    unit = {
        "sum": a.unit,
        "diff": "%p" if a.unit == b.unit == "%" else a.unit,
        "which_larger": a.unit,
        "ratio": "%" if scale == 100 else "배",
    }
    how_ko = {"sum": "합", "diff": "차이", "ratio": "비율", "which_larger": "비교"}[how]
    out = plan_validation.Table(
        rows, None, unit[how], f"{a.label or ''} − {b.label or ''} {how_ko}".strip()
    )
    if how in ("sum", "ratio"):
        out.label = (
            f"{a.label or ''} {'+' if how == 'sum' else '÷'} {b.label or ''} {how_ko}".strip()
        )
    if rhs_factor is not None:
        left, right = a.label or a.indicator or "", b.label or b.indicator or ""
        out.label = f"{left} − ({right} × {rhs_factor:g})"
    if larger:
        out.meta["larger"] = larger
    return out


def _combine_scalars(
    a: plan_validation.Table, b: plan_validation.Table, how: str, scale: float
) -> plan_validation.Table:
    """'상위 3곳 평균'과 '최하위 세종'처럼 지역이 다른 값 하나끼리."""
    (ra, va), (rb, vb) = (next(iter(t.rows.items())) for t in (a, b))
    pa, pb = (sorted(row, key=plan_validation._period_key)[-1] for row in (va, vb))
    x, y = va[pa], vb[pb]
    sign = {"sum": "+", "ratio": "÷"}.get(how, "−")
    how_ko = {"sum": "합", "diff": "차이", "ratio": "비율", "which_larger": "비교"}[how]
    key = f"{ra} {sign} {rb}"
    unit = ("%" if scale == 100 else "배") if how == "ratio" else a.unit
    if how == "diff" and a.unit == b.unit == "%":
        unit = "%p"
    label = f"{a.indicator or a.label or ''} {how_ko}".strip()
    out = plan_validation.Table({key: {pa: _combine_value(x, y, how, scale)}}, None, unit, label)
    out.meta["scalar"] = {"a": (ra, x), "b": (rb, y), "unit": a.unit, "how": how}
    if how == "which_larger" and x is not None and y is not None:
        out.meta["larger"] = {key: "a" if x > y else "b" if y > x else "같음"}
    return out


def _agg(how: str, xs: list[float]) -> float:
    if how == "mean":
        return sum(xs) / len(xs)
    return {"median": median, "sum": sum, "max": max, "min": min}[how](xs)


def aggregate(
    t: plan_validation.Table, how: str, over: str = "regions", asked: list[str] | None = None
) -> plan_validation.Table:
    """여러 지역이나 시점의 값을 하나로 모은다.

    이름을 댄 지역은 하나라도 값이 없으면 모으지 않는다. 전체 지역을 모을 때는 값이 없는 지역을 빼고
    meta에 남긴다.

    Args:
        t: 지역과 시점의 값 표.
        how: 모으는 방법(합, 평균 등).
        over: regions면 전국을 뺀 지역을, years면 지역마다 시점을 모은다.
        asked: 모으려고 가져온 지역 목록. 정해지지 않았으면 None.

    Returns:
        모은 값 표. 시점을 모으면 시점 이름이 '첫해~끝해'가 된다.
    """
    if over == "years":
        ps = t.periods()
        if len(ps) < 2:
            raise plan_validation.PlanError("missing_data", None, "모을 시점이 하나뿐")
        span = f"{ps[0]}~{ps[-1]}"
        rows = {}
        for r, row in t.rows.items():
            xs = [v for p in ps if (v := row.get(p)) is not None]
            rows[r] = {span: _round(_agg(how, xs)) if len(xs) == len(ps) else None}
        if not any(v[span] is not None for v in rows.values()):
            raise plan_validation.PlanError(
                "missing_data", None, f"기간 전체의 값이 없어 {plan_exec.AGG_KO[how]}을 낼 수 없음"
            )
        label = f"{t.label or t.indicator or ''} {plan_exec.AGG_KO[how]}".strip()
        out = plan_validation.Table(rows, t.indicator, t.unit, label, order=t.order)
        out.meta["agg"] = {"how": how, "over": over, "periods": ps}
        return out
    members = [r for r in t.regions() if r != plan_exec.NATION and t.single(r) is not None]
    if not members:
        raise plan_validation.PlanError("missing_data", None, "모을 값이 없음")
    if asked is not None:
        absent = [r for r in asked if r != plan_exec.NATION and r not in members]
        if absent:
            raise plan_validation.PlanError(
                "missing_data",
                None,
                f"{'·'.join(absent)} 자료가 없어 {plan_exec.AGG_KO[how]}을 낼 수 없음",
            )
    skipped = [r for r in t.regions() if r != plan_exec.NATION and r not in members]
    skipped += [r for r in t.meta.get("no_data") or [] if r not in t.rows and r not in skipped]
    if how != "median" and len(members) == 1 and len(t.rows) == 1 and not skipped:
        out = plan_validation.Table(dict(t.rows), t.indicator, t.unit, t.label, order=t.order)
        out.meta = {**t.meta, "agg": {"how": how, "over": over, "members": members, "single": True}}
        return out
    shown = "·".join(members) if len(members) <= 3 else f"{len(members)}곳"
    key = f"{shown} {plan_exec.AGG_KO[how]}"
    value = _round(_agg(how, [t.single(r) for r in members]))
    label = f"{t.label or t.indicator or ''} {plan_exec.AGG_KO[how]}".strip()
    out = plan_validation.Table({key: {t.last_period(): value}}, t.indicator, t.unit, label)
    out.meta["agg"] = {"how": how, "over": over, "members": members}
    if skipped:
        out.meta["agg"]["skipped"] = skipped
    return out


def rank(
    t: plan_validation.Table,
    top: int | None = None,
    top_pct: float | None = None,
    ascending: bool = False,
) -> plan_validation.Table:
    scored = [
        (r, t.single(r)) for r in t.regions() if r != plan_exec.NATION and t.single(r) is not None
    ]
    if not scored:
        raise plan_validation.PlanError("missing_data", None, "순위를 매길 값이 없음")
    scored.sort(key=lambda x: (x[1], x[0]), reverse=not ascending)
    n = top if top is not None else max(1, math.ceil(len(scored) * float(top_pct) / 100))
    chosen = scored[:n]
    chosen += [x for x in scored[n:] if x[1] == chosen[-1][1]]
    rows = {r: {t.last_period(): v} for r, v in chosen}
    out = plan_validation.Table(rows, t.indicator, t.unit, t.label, order=[r for r, _ in chosen])
    out.meta["total_regions"] = len(scored)
    out.meta["ascending"] = ascending
    return out


def _test(key: str, x: float):
    return {
        "ge": lambda v: v >= x,
        "gt": lambda v: v > x,
        "le": lambda v: v <= x,
        "lt": lambda v: v < x,
    }[key]


def filter_(
    t: plan_validation.Table,
    cond: dict[str, Any],
    every: bool = False,
    base_table: plan_validation.Table | None = None,
) -> plan_validation.Table:
    """조건을 만족하는 지역만 남긴다.

    Args:
        t: 지역과 시점의 값 표.
        cond: 거를 조건.
        every: True면 모든 시점이 조건을 만족하는 지역만 남긴다.
        base_table: above나 below의 기준이 앞 단계의 값 하나일 때 그 표.

    Returns:
        거른 값 표.
    """
    key, arg = next(iter(cond.items()))
    values = {r: t.single(r) for r in t.regions() if t.single(r) is not None}
    if every and key in ("ge", "gt", "le", "lt"):
        test = _test(key, float(arg))
        keep = [
            r
            for r, row in t.rows.items()
            if r != plan_exec.NATION
            and row
            and all(v is not None and test(v) for v in row.values())
        ]
        out = plan_validation.Table(
            {r: dict(t.rows[r]) for r in keep}, t.indicator, t.unit, t.label, order=keep
        )
        out.meta.update(
            cond=cond,
            every=True,
            period=t.periods()[-1] if t.periods() else None,
            total_regions=len([r for r in t.rows if r != plan_exec.NATION]),
        )
        return out
    if key in ("above", "below"):
        if base_table is not None:
            if len(base_table.rows) != 1:
                raise plan_validation.PlanError(
                    "bad_plan", None, "비교 기준 step 은 값 하나여야 함"
                )
            base_region, row = next(iter(base_table.rows.items()))
            base = row[sorted(row, key=plan_validation._period_key)[-1]] if row else None
        else:
            base_region = arg if isinstance(arg, str) else plan_exec.NATION
            base = t.single(base_region)
        if base is None:
            raise plan_validation.PlanError(
                "missing_data", None, f"비교 기준 {base_region} 의 값이 없음"
            )
        keep = [
            r
            for r, v in values.items()
            if r not in (base_region, plan_exec.NATION)
            and (v > base if key == "above" else v < base)
        ]
    elif key in ("top_pct", "bottom_pct"):
        ranked = sorted(
            (r for r in values if r != plan_exec.NATION),
            key=lambda r: values[r],
            reverse=key == "top_pct",
        )
        n = max(1, math.ceil(len(ranked) * float(arg) / 100))
        keep = ranked[:n]
    else:
        test = _test(key, float(arg))
        keep = [r for r, v in values.items() if r != plan_exec.NATION and test(v)]
    rows = {r: dict(t.rows[r]) for r in keep}
    out = plan_validation.Table(rows, t.indicator, t.unit, t.label, order=keep)
    out.meta["cond"] = cond
    if key in ("above", "below"):
        out.meta["base"] = (base_region, base)
    out.meta["period"] = t.periods()[-1] if t.periods() else None
    out.meta["total_regions"] = len([r for r in values if r != plan_exec.NATION])
    return out


def pick(t: plan_validation.Table, regions: list[str]) -> plan_validation.Table:
    rows = {r: dict(t.rows[r]) for r in regions if r in t.rows}
    if not rows:
        raise plan_validation.PlanError("missing_data", None, "앞 step 이 남긴 지역이 이 표에 없음")
    return plan_validation.Table(
        rows, t.indicator, t.unit, t.label, order=[r for r in regions if r in rows]
    )
