"""지표의 단일 값, 추이와 기간 비교를 계산한다."""

from __future__ import annotations

from datetime import date

from app.services.calculation import analysis
from app.services.statistics import indicators
from app.services.statistics.indicator import (
    indicator_components,
    indicator_periods,
    indicator_regions,
    indicator_result,
)


def value(indicator, region, year, sex="계", ages=None):
    name, ind, regs, err = indicators._prepare(
        indicator, indicator_regions.member_names(region), year, ages
    )
    if err:
        return err
    for reg in regs:
        if bad := indicators._check(name, ind, reg, year, year):
            if indicator_components._older_total(name, ind, bad, year, ages):
                from app.services.statistics import lookup

                return lookup.value(indicator_components.OLDER_TOTAL, region, year, sex)
            return bad
    codes = [r["region_code"] for r in regs]
    comps = indicators._components(codes, year, year, sex, ind.get("band"), ind.get("area"), ind)
    code, shown, comps = indicator_regions._as_one(region, regs, comps, ind)
    comp = comps.get((year, code))
    v = ind["calc"](comp) if comp else None
    out = indicators._base(
        name,
        ind,
        region=shown,
        year=year,
        sex=sex,
        value=indicator_result._r(v, ind),
        notes=indicator_regions._region_notes(regs)
        + indicator_result._optional(indicator_components._area_note(comps, year)),
    )
    if ind.get("area") and comp and comp.get("area"):
        out["area_km2"] = round(comp["area"], 2)
        out["population"] = int(comp["total"])
    if ind.get("operands") and comp and v is not None:
        out["operands"] = [
            {
                "label": label,
                "value": indicator_result._operand(comp.get(key)),
                "unit": unit,
                "tbl_id": indicators.OPERAND_TABLES.get(
                    key, indicators.POP_TABLE
                ),  # 세대수 · 외국인 · 면적은 다른 표
            }
            for key, label, unit in ind["operands"]
        ]
    return indicators._mark_monthly(out, (comp or {}).get("as_of"), year, ind)


def trend(indicator, region, start_year, end_year, sex="계", ages=None):
    name, ind, regs, err = indicators._prepare(
        indicator, indicator_regions.member_names(region), end_year, ages
    )
    if err:
        return err
    month = indicator_periods._asked_month(ind)
    _, hi, month_ok = indicators._years_of(ind)
    deferred = bool(month and month_ok and end_year > hi)
    available = True if deferred else None
    for reg in regs:
        if bad := indicators._check(
            name, ind, reg, start_year, end_year, monthly_available=available
        ):
            if indicator_components._older_total(name, ind, bad, start_year, ages):
                from app.services.statistics import lookup

                return lookup.trend(
                    indicator_components.OLDER_TOTAL, region, start_year, end_year, sex
                )
            return bad
    codes = [r["region_code"] for r in regs]
    comps = indicators._components(
        codes, start_year, end_year, sex, ind.get("band"), ind.get("area"), ind
    )
    code, shown, comps = indicator_regions._as_one(region, regs, comps, ind)
    if deferred and not any(c.get("as_of") for c in comps.values()):
        return indicators._check(name, ind, regs[0], start_year, end_year, monthly_available=False)
    raw = [(y, v) for (y, _), c in sorted(comps.items()) if (v := ind["calc"](c)) is not None]
    if not raw:
        return indicators._base(
            name, ind, "missing_data", reason=f"{shown}의 기간 자료가 없습니다."
        )
    series = [{"year": y, "value": indicator_result._r(v, ind)} for y, v in raw]
    out = indicators._base(
        name,
        ind,
        region=shown,
        sex=sex,
        series=series,
        change=_trend_change(raw, ind) if len(raw) > 1 else {},
        notes=list(
            dict.fromkeys(
                n for c in codes for n in indicators._change_notes(c, start_year, end_year)
            )
        )
        + indicator_result._series_break_notes(start_year, end_year)
        + indicator_result._optional(indicator_components._area_note(comps, end_year)),
    )
    for point in series:
        if as_of := (comps.get((point["year"], code)) or {}).get("as_of"):
            point["as_of"] = as_of
    if month:
        if any(p.get("as_of") for p in series):
            out["basis"] = f"주민등록인구, 해마다 {month}월 말 기준 (KOSIS 월별 자료)"
            if len(series) < end_year - start_year + 1:
                out["notes"].append(f"{month}월 자료가 있는 해만 표시했습니다.")
        else:
            out["notes"].append(f"{month}월 자료가 없어 연간 값으로 답했습니다.")
    elif (as_of := series[-1].get("as_of")) and series[-1]["year"] == end_year:
        hi = indicators._data_years()[1]
        out["basis"] = f"주민등록인구, {hi}년까지 12월 말 · 마지막 값은 {as_of} 기준"
        out["notes"].append(
            f"{end_year}년 값은 {as_of} 기준입니다 "
            f"(KOSIS 월별 자료의 최신 달, {hi}년까지는 12월 말)"
        )
    return out


def _trend_change(raw, ind):
    (from_year, first), (to_year, last) = raw[0], raw[-1]
    change = {
        "from_year": from_year,
        "to_year": to_year,
        "diff": indicator_result._r(indicator_result._diff(first, last, ind["kind"]), ind),
        "diff_unit": indicator_result._diff_unit(ind),
    }
    if ind["kind"] == "count" or ind.get("rate"):
        change["rate"] = round(analysis.growth_rate(first, last), 2)
        change["rate_unit"] = "%"
        if first > 0 and last > 0:
            change["cagr"] = round(((last / first) ** (1 / (to_year - from_year)) - 1) * 100, 1)
    elif ind["kind"] == "ratio" and first:
        change["relative_rate"] = round(analysis.growth_rate(first, last), 1)
    return change


def _with_projection_compare(bad, name, ind, regs, year):
    """기간 밖 미래 해를 견주는 질문: 첫 지역 하나의 장래추계 대안을 모든 지역의 추계값 비교로
    바꾼다 (한 지역 값만 내면 견준 차이가 빠진다). 한 지역이라도 추계값이 없으면 그대로 둔다"""
    if (
        len(regs) < 2
        or bad.get("status") != "out_of_range"
        or (bad.get("suggestion") or {}).get("status") != "ok"
    ):
        return bad
    projs = [indicators.projection(name, reg["region_code"], year) for reg in regs]
    if any(p.get("status") != "ok" or p.get("value") is None for p in projs):
        return bad
    kind = ind["kind"]
    ordered = sorted(projs, key=lambda p: -p["value"])
    gap = indicator_result._diff(ordered[-1]["value"], ordered[0]["value"], kind)
    notes = list(dict.fromkeys(n for p in projs for n in p.get("notes") or []))
    first = projs[0]
    bad["suggestion"] = {
        **{k: first[k] for k in ("status", "unit", "is_projection", "scenario") if k in first},
        **{k: first[k] for k in ("source", "basis", "tbl_id", "url") if k in first},
        "indicator": name,
        "kind": kind,
        "year": year,
        "region": " · ".join(p["region"] for p in projs),
        "values": [{"region": p["region"], "value": p["value"]} for p in ordered],
        "highest": ordered[0]["region"],
        "lowest": ordered[-1]["region"],
        "gap": indicator_result._round(gap, kind)
        if kind == "count"
        else round(gap, ind.get("digits", 2)),
        "gap_unit": indicator_result._diff_unit(ind),
        "notes": notes,
    }
    return bad


def compare(indicator, regions, year, sex="계", ages=None):
    name, ind, regs, err = indicators._prepare(indicator, regions, year, ages)
    if err:
        return err
    _, hi, month_ok = indicators._years_of(ind)
    # 월별 자료는 올해까지만 있다. 뒤 해(장래)까지 있다고 보면 기간 밖 확인을 건너뛰어, 그 뒤
    # 없어진 지역을 '그해에 없던 지역'으로 거절하고 장래추계로 답하지 못한다
    monthly = month_ok and hi < year <= date.today().year
    for reg in regs:
        if bad := indicators._check(name, ind, reg, year, year, monthly_available=monthly):
            return _with_projection_compare(bad, name, ind, regs, year)
    comps = indicators._components(
        [r["region_code"] for r in regs], year, year, sex, ind.get("band"), ind.get("area"), ind
    )
    if monthly and not any(c.get("as_of") for c in comps.values()):
        return indicators._check(name, ind, regs[0], year, year, monthly_available=False)
    values, raw = [], {}
    for reg in regs:
        comp = comps.get((year, reg["region_code"]))
        raw[reg["display"]] = ind["calc"](comp) if comp else None
        values.append(
            {"region": reg["display"], "value": indicator_result._r(raw[reg["display"]], ind)}
        )
    values.sort(key=lambda x: (raw[x["region"]] is None, -(raw[x["region"]] or 0)))
    valid = [x for x in values if x["value"] is not None]
    gap = (
        indicator_result._diff(raw[valid[-1]["region"]], raw[valid[0]["region"]], ind["kind"])
        if len(valid) >= 2
        else None
    )
    out = indicators._base(
        name,
        ind,
        year=year,
        sex=sex,
        values=values,
        highest=valid[0]["region"] if valid else None,
        lowest=valid[-1]["region"] if valid else None,
        gap=indicator_result._round(gap, ind["kind"])
        if ind["kind"] == "count"
        else (round(gap, ind.get("digits", 2)) if gap is not None else None),
        gap_unit=indicator_result._diff_unit(ind),
        notes=indicator_regions._region_notes(regs)
        + indicator_result._optional(indicator_components._area_note(comps, year)),
    )
    as_of = next((c["as_of"] for c in comps.values() if c.get("as_of")), None)
    if as_of and len(valid) < len(values):
        missing = ", ".join(x["region"] for x in values if x["value"] is None)
        out["notes"].append(
            f"{as_of} 자료를 확인하지 못한 지역은 비교에서 제외했습니다 ({missing})."
        )
    return indicators._mark_monthly(out, as_of, year, ind)
