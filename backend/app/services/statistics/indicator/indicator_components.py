"""계산식에 필요한 인구·가구·면적 등의 통계값을 조회한다."""

from __future__ import annotations

from app.core.stats_db import StatsTableMissing
from app.services.statistics import indicators, population_latest
from app.services.statistics.indicator import indicator_periods


def _components(codes, y0, y1, sex, band=None, area=False, ind=None):
    marks = ", ".join("?" for _ in codes)
    lo, hi = band or (0, None)
    rows = indicators._rows(
        f"""
        select year, region_code,
               sum(population) filter (where age is null)          as total,
               sum(population) filter (where age between 0 and 14) as young,
               sum(population) filter (where age between 15 and 64) as working,
               sum(population) filter (where age >= 65)            as old,
               sum(population) filter (where age >= ? and age <= coalesce(?, 999)) as band
        from population
        where sex = ? and year between ? and ? and region_code in ({marks})
        group by year, region_code
        order by region_code, year
    """,
        [lo, hi, sex, y0, y1, *codes],
    )
    out = {(r["year"], r["region_code"]): r for r in rows}
    ind = ind or {}
    monthly = indicator_periods._month_comps(codes, sex, y0, y1, ind)
    if monthly and indicator_periods._asked_month(ind):
        # 특정 월의 비교에는 같은 월에 조회된 값만 쓴다. 월별 값이 모두 없을 때만 연간을 쓴다.
        out.clear()
    for (year, code), m in monthly.items():
        out[(year, code)] = {
            **{k: m[k] for k in ("total", "young", "working", "old")},
            "year": year,
            "region_code": code,
            "band": population_latest.band(m, lo, hi),
            "as_of": f"{m['year']}년 {m['month']}월 말",
            "month": m["month"],
        }
    if area:
        _attach_area(out, codes, y1)
    if ind.get("sexes"):
        _attach_sexes(out, codes, y0, y1)
    if ind.get("median"):
        _attach_median(out, codes, y0, y1, sex)
    if ind.get("households"):
        _attach_households(out, codes, y0, y1)
    if ind.get("foreigners"):
        _attach_foreigners(out, codes, y0, y1, sex)
    return out


def _median_age(ages):
    counts = sorted((a, n) for a, n in ages.items() if a is not None and n)
    total = sum(n for _, n in counts)
    if not total:
        return None
    half, cum = total / 2, 0
    for age, n in counts:
        if cum + n >= half:
            return age + (half - cum) / n
        cum += n
    return None


def _attach_sexes(comps, codes, y0, y1):
    marks = ", ".join("?" for _ in codes)
    rows = indicators._rows(
        f"""
        select year, region_code, sex, sum(population) as total from population
        where age is null and sex in ('남', '여') and year between ? and ?
              and region_code in ({marks})
        group by year, region_code, sex
    """,
        [y0, y1, *codes],
    )
    got = {(r["year"], r["region_code"], r["sex"]): r["total"] for r in rows}
    monthly = {s: indicator_periods._matching_months(comps, s) for s in ("남", "여")}
    for (year, code), comp in comps.items():
        for s, key in (("남", "male"), ("여", "female")):
            comp[key] = (
                (monthly[s].get((year, code)) or {}).get("total")
                if comp.get("as_of")
                else got.get((year, code, s))
            )
        if None not in (comp["male"], comp["female"]):
            comp["both"] = comp["male"] + comp["female"]  # 물은 성별과 관계없는 전체


def _attach_median(comps, codes, y0, y1, sex):
    marks = ", ".join("?" for _ in codes)
    rows = indicators._rows(
        f"""
        select year, region_code, age, sum(population) as n from population
        where age is not null and sex = ? and year between ? and ? and region_code in ({marks})
        group by year, region_code, age
    """,
        [sex, y0, y1, *codes],
    )
    ages = {}
    for r in rows:
        ages.setdefault((r["year"], r["region_code"]), {})[r["age"]] = r["n"]
    monthly = indicator_periods._matching_months(comps, sex)
    for key, comp in comps.items():
        counts = (monthly.get(key) or {}).get("ages") if comp.get("as_of") else ages.get(key)
        comp["age_counts"] = counts or {}
        comp["median_age"] = _median_age(comp["age_counts"])


def _attach_households(comps, codes, y0, y1):
    from app.services.statistics import lookup

    try:
        got = lookup._fetch({"table": indicators.HH_TABLE, "item_id": "T1"}, list(codes), y0, y1)
    except StatsTableMissing:
        return
    for key, comp in comps.items():
        comp["households"] = got.get(key)


def _attach_foreigners(comps, codes, y0, y1, sex):
    from app.services.statistics import lookup

    src = {
        "table": indicators.FOREIGN_TABLE,
        "item_id": "H001",
        "filters": {"c2_id": indicators.FOREIGN_SEX.get(sex, "0"), "c3_id": "B001"},
    }
    try:
        got = lookup._fetch(src, list(codes), y0, y1)
    except StatsTableMissing:
        return
    for key, comp in comps.items():
        comp["foreigners"] = got.get(key)


def _years_of(ind):
    lo, hi = indicators._data_years()
    if ind.get("foreigners"):
        from app.services.statistics import lookup

        try:
            flo, fhi = lookup._years({"table": indicators.FOREIGN_TABLE, "item_id": "H001"})
        except StatsTableMissing:
            return lo, hi, False
        return max(lo, flo), min(hi, fhi), False
    return lo, hi, True


# 1세별 주민등록인구 표(POP_TABLE)보다 앞선 해의 총인구: 같은 주민등록인구의 시군구 총인구 표
# (1992년부터, 두 표가 겹치는 해의 값이 같다)
OLDER_TOTAL = {
    "name": "총인구",
    "unit": "명",
    "sources": [
        {
            "table": "DT_1B040A3",
            "level": "시군구",
            "by_sex": {
                "계": {"item_id": "T20"},
                "남": {"item_id": "T21"},
                "여": {"item_id": "T22"},
            },
        }
    ],
}


def _older_total(name, ind, bad, y0, ages) -> bool:
    """1세별 표보다 앞선 해를 물은 총인구인가 (연령 · 면적 없이). 그러면 시군구 총인구 표로 답한다.
    그해에 없던 지역(region_not_in_year)처럼 다른 까닭의 거절은 그대로 둔다"""
    if name != "총인구" or ages or ind.get("band") or ind.get("area"):
        return False
    lo, _, _ = indicators._years_of(ind)
    return (bad or {}).get("status") == "out_of_range" and y0 < lo


def _attach_area(comps, codes, y1):
    marks = ", ".join("?" for _ in codes)
    rows = indicators._rows(
        "select year, region_code, area_km2 from area"
        f" where year <= ? and region_code in ({marks})",
        [y1, *codes],
    )
    by_code = {}
    for r in rows:
        by_code.setdefault(r["region_code"], {})[r["year"]] = r["area_km2"]
    for (year, code), comp in comps.items():
        years = [y for y in by_code.get(code, {}) if y <= year]
        if years:
            comp["area"] = by_code[code][max(years)]
            comp["area_year"] = max(years)


def _area_missing(name, ind):
    if not ind.get("area"):
        return None
    try:
        if indicators._rows("select 1 from area limit 1"):
            return None
    except StatsTableMissing:
        pass
    return indicators._base(
        name,
        ind,
        "missing_data",
        reason="인구밀도 계산에 쓰는 행정구역 면적 자료가 아직 적재되지 않았습니다.",
    )


def _area_note(comps, year):
    for (y, _), c in comps.items():
        if y == year and c.get("area_year") and c["area_year"] != year:
            return f"{year}년 면적 자료가 아직 없어 {c['area_year']}년 말 면적으로 계산했습니다"
    return None
