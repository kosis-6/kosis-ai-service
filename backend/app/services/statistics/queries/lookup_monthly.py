"""월별·누적 통계와 장래 추계의 조회 범위를 처리한다."""

from __future__ import annotations

from app.services.calculation import analysis
from app.services.language import monthref
from app.services.language.josa import josa
from app.services.statistics import indicators as ind_mod
from app.services.statistics import lookup
from app.services.statistics.queries import (
    lookup_cells,
    lookup_metadata,
    lookup_prepare,
    lookup_series,
)


# ---- 달 묶음 합 (월별 자료) --------------------------------------------------------
def _pick_monthly(spec, level, sex):
    """요청한 지역 수준과 성별을 조회할 수 있는 월별 출처를 고른다."""
    for s in spec.get("monthly_sources") or []:
        if lookup.LEVELS[s["level"]] < lookup.LEVELS[level] or (
            sex in lookup.SEX_WORDS and not s.get("by_sex")
        ):
            continue
        if (src := lookup_metadata._effective(s, sex)) is not None:
            return src
    return None


def month_sum(spec, region, year, m0, m1, sex="계", *, ages=None, end_year=None):
    """한 지역의 시작 연월부터 종료 연월까지의 값을 더한다."""
    if not (sources := spec.get("monthly_sources")):
        return None
    end_year = year if end_year is None else end_year
    p0, p1 = year * 100 + m0, end_year * 100 + m1
    if not (1 <= m0 <= 12 and 1 <= m1 <= 12 and p0 <= p1):
        return {"status": "out_of_range", "reason": "시작 연월과 종료 연월을 확인해 주세요."}

    regs = lookup._resolve(spec, [region], end_year)
    if isinstance(regs, dict):
        return regs
    (reg,) = regs
    name, code = reg["display"], reg["region_code"]
    level = lookup_prepare._level(regs)
    src = _pick_monthly(spec, level, sex)
    if src is None:
        top = max((s["level"] for s in sources), key=lookup.LEVELS.get)
        if lookup.LEVELS[top] >= lookup.LEVELS[level]:
            return {
                "status": "band_mismatch",
                "indicator": spec["name"],
                "region": name,
                "reason": f"{josa(spec['name'], '은는')} 월별 자료에서 요청하신 성별을 "
                "구분해 계산할 수 없습니다.",
            }
        return {
            "status": "no_region_level",
            "indicator": spec["name"],
            "reason": f"{josa(spec['name'], '은는')} 월별 자료가 {top} 단위까지만 있습니다.",
            "level": top,
            "region": name,
        }
    if ages and not src.get("age_dim"):
        age = ind_mod.age_label(ages[0])
        result = {
            "status": "band_mismatch",
            "indicator": spec["name"],
            "region": name,
            "reason": f"{josa(spec['name'], '은는')} 월별 자료에 연령 구분이 없어 "
            f"{age}의 값을 계산할 수 없습니다.",
        }
        if table := spec.get("annual_age_table"):
            result.update(lookup_series._source_info({"table": table}))
            result["alternative"] = "연간 연령별 자료는 아래 KOSIS 통계표에서 확인할 수 있습니다"
        return result
    try:
        age_codes, label, notes = lookup_prepare._ages(src, ages)
    except lookup.AgeMismatch:
        return lookup_prepare._band_mismatch(spec, src, ages)

    lo, hi = lookup_metadata._month_range(src["table"], lookup_metadata._items(src))
    if lo is None or p0 < lo or p1 > hi:
        shown = f"{lo // 100}년 {lo % 100}월~{hi // 100}년 {hi % 100}월" if lo else "없음"
        return {
            "status": "out_of_range",
            "indicator": spec["name"],
            "reason": f"{spec['name']} 월별 자료는 {shown}만 있습니다.",
            "available_years": [lo // 100, hi // 100] if lo else None,
            "region": name,
        }
    got = lookup._sum(
        src, [code], p0, p1, "item_id", src.get("filters", {}), age_codes, monthly=True
    )
    periods = [
        y * 100 + month
        for y in range(year, end_year + 1)
        for month in range(m0 if y == year else 1, (m1 if y == end_year else 12) + 1)
    ]
    same_year = year == end_year
    month_names = {p: f"{p % 100}월" if same_year else f"{p // 100}년 {p % 100}월" for p in periods}
    if missing := [month_names[p] for p in periods if got.get((p, code)) is None]:
        missing = ", ".join(missing)
        if same_year:
            missing = f"{year}년 {missing}"
        return {
            "status": "missing_data",
            "indicator": spec["name"],
            "reason": f"{missing} 값이 없습니다.",
            "region": name,
        }
    span = (
        f"{year}년 {monthref.label(m0, m1)}"
        if same_year
        else f"{month_names[p0]}~{month_names[p1]}"
    )
    return lookup._base(
        spec,
        src,
        label=label,
        year=end_year,
        region=name,
        sex=sex,
        value=lookup_prepare._round(sum(got[p, code] for p in periods), spec),
        members=[
            {"region": month_names[p], "value": lookup_prepare._round(got[p, code], spec)}
            for p in periods
        ],
        months=[m0, m1],
        as_of=span,
        period_label=span,
        source_cell=lookup_cells._source_cell(src, code, p0, p1, age_codes, monthly=True),
        formula=f"{span} 월별 값의 합",
        notes=[*notes, f"{span} 합계입니다 (월별 자료)"],
    )


def year_to_date(spec, region, year, sex="계", ages=None):
    """그해 1월부터 월별 자료의 마지막 달까지의 합과 전년 같은 기간의 합 (건수 지표).
    연간 자료가 아직 없는 올해 값을 기간 추이에 따로 붙일 때 쓴다 (qa._period_tail).
    월별 출처가 없거나 그해 월별 값이 아직 없으면 None"""
    if lookup.kind_of(spec) != "count" or not spec.get("monthly_sources"):
        return None
    regs = lookup._resolve(spec, [region], year)
    if isinstance(regs, dict):
        return None
    src = _pick_monthly(spec, lookup_prepare._level(regs), sex)
    if src is None:
        return None
    _, last = lookup_metadata._month_range(src["table"], lookup_metadata._items(src))
    if last is None or last // 100 != year:
        return None
    m = last % 100
    cur = month_sum(spec, region, year, 1, m, sex, ages=ages)
    if not cur or cur.get("status") != "ok":
        return None
    out = {
        "year": year,
        "months": [1, m],
        "label": cur["period_label"],
        "value": cur["value"],
        **{k: cur[k] for k in ("source", "basis", "tbl_id", "url") if cur.get(k)},
    }
    prev = month_sum(spec, region, year - 1, 1, m, sex, ages=ages)
    if prev and prev.get("status") == "ok" and prev.get("value"):
        out["prev_value"] = prev["value"]
        out["diff"] = lookup_prepare._round(cur["value"] - prev["value"], spec)
        out["rate"] = round(analysis.growth_rate(prev["value"], cur["value"]), 2)
    return out


def projection_values(spec, region, y0, y1):
    """사전 지표의 장래추계 값 (projection_sources). {"values": {연도: 값}, 시나리오 · 출처}.
    추계 출처가 없거나 그 지역 단위의 추계표가 없으면 None. 추계표가 천 명 단위면 scale 로 명으로"""
    sources = spec.get("projection_sources") or []
    if not sources:
        return None
    regs = lookup._resolve(spec, [region], y0)
    if isinstance(regs, dict):
        return None
    level, code = lookup_prepare._level(regs), regs[0]["region_code"]
    for src in sources:
        if src.get("national_only") and level != "전국":
            continue
        if lookup.LEVELS[src["level"]] < lookup.LEVELS[level]:
            continue
        got = lookup._fetch(src, [code], y0, y1)
        scale = src.get("scale", 1)
        values = {
            y: lookup_prepare._round(v * scale, spec)
            for (y, _), v in sorted(got.items())
            if v is not None
        }
        if values:
            info = lookup_series._source_info(src)
            if src.get("basis"):
                info["basis"] = src["basis"]
            return {
                "values": values,
                "scenario": src.get("scenario") or "중위 추계",
                "rounded": src.get("rounded"),
                **info,
            }
    return None
