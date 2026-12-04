"""월별·연도별 조회 가능 시점과 지역 신설 시점을 처리한다."""

from __future__ import annotations

from app.services.language.josa import josa
from app.services.statistics import indicators, population_latest
from app.services.statistics.indicator import indicator_regions, indicator_result


def _asked_month(ind=None) -> int | None:
    """질문이 물은 한 달 (lookup.MONTHS). 인구는 한 시점(그달 말)의 값이라 여러 달은 더하지 않고,
    세대수 · 외국인처럼 연간 자료만 있는 값을 쓰는 지표는 그달 인구와 섞지 않는다"""
    from app.services.statistics import lookup

    months = lookup.MONTHS.get()
    if not months or months[0] != months[1]:
        return None
    if ind and (ind.get("households") or ind.get("foreigners")):
        return None
    return months[0]


def _month_comps(codes, sex, y0, y1, ind=None):
    """KOSIS 월별 자료로 채울 (연도, 지역)의 값. 물은 달이 있으면 기간의 해마다 그달 말,
    없으면 수집본 다음 해의 최신 달(그해가 지났으면 12월 말)"""
    if month := _asked_month(ind):
        out = {}
        for year in range(y0, y1 + 1):
            out.update({(year, c): m for c, m in _exact_month(codes, sex, year, month).items()})
        return out
    if y1 > indicators._data_years()[1]:
        return {(y1, c): m for c, m in indicators._month_values(list(codes), sex, y1).items()}
    return {}


def _exact_month(codes, sex, year, month):
    if not codes:
        return {}
    got = population_latest.components_many(list(codes), sex, f"{year}{month:02d}")
    return {c: m for c, m in got.items() if (m["year"], m["month"]) == (year, month)}


def _matching_months(comps, sex):
    periods = {}
    for (year, code), comp in comps.items():
        if month := comp.get("month"):
            periods.setdefault((year, month), []).append(code)
    return {
        (year, code): m
        for (year, month), codes in periods.items()
        for code, m in _exact_month(codes, sex, year, month).items()
    }


def _month_values(codes, sex, year):
    latest = population_latest.components_many(codes, sex)
    if any(m["year"] > year for m in latest.values()):
        months = [12]
    else:
        months = sorted({m["month"] for m in latest.values() if m["year"] == year}, reverse=True)
    # 같은 달 자료가 가장 많은 시점을 고르고, 자료 수가 같으면 최신 달을 쓴다.
    best = {}
    for month in months:
        same = {c: m for c, m in latest.items() if (m["year"], m["month"]) == (year, month)}
        aligned = same | _exact_month([c for c in codes if c not in same], sex, year, month)
        if len(aligned) > len(best):
            best = aligned
        if len(best) == len(codes):
            break
    return best


def _monthly(code, sex, year, ind=None):
    if _asked_month(ind):
        return _month_comps([code], sex, year, year, ind).get((year, code))
    if year <= indicators._data_years()[1]:
        return None
    return indicators._month_values([code], sex, year).get(code)


def latest_year(region_names, sex="계"):
    """연도를 말하지 않은 질문의 '가장 최근 해'. 지역이 여럿이면 모든 지역이 함께 있는 가장 최근
    해다: 첫 지역만 보면 서울(올해 월별 값 있음)과 전라남도(2025년까지 있는 지역)를 견줄 때 올해가
    되어 '전라남도는 2025년까지 있는 지역입니다'로 거절됐다 (12/01)"""
    hi = indicators._data_years()[1]
    if not region_names:
        m = population_latest.components("00", sex)
        return m["year"] if m and m["year"] > hi else hi
    years = []
    for name in (n for region in region_names for n in indicator_regions.member_names(region)):
        reg = indicators.resolve_region(name, None, sigungu=True)
        if reg.get("status") != "ok":
            return hi
        m = population_latest.components(reg["region_code"], sex)
        year = m["year"] if m and m["year"] > hi else hi
        if (until := reg.get("valid_to")) and until < year:
            year = until  # 통합 · 폐지된 지역: 있던 마지막 해까지
        years.append(year)
    return min(years)


def _mark_monthly(out, as_of, year, ind=None):
    if out.get("status") != "ok" or not as_of:
        return out
    out["as_of"] = as_of
    out["basis"] = f"주민등록인구, {as_of} 기준 (KOSIS 월별 자료)"
    if _asked_month(ind):
        note = f"물은 달의 값이라 KOSIS 월별 자료의 {as_of} 값입니다"
    else:
        hi = indicators._data_years()[1]
        which = "12월" if as_of.endswith("12월 말") else "최신 달"
        note = (
            f"{hi}년까지는 수집한 연간(12월 말) 자료이고, {year}년은 KOSIS 월별 자료의 {which}"
            f"({as_of}) 값입니다"
        )
    out.setdefault("notes", []).append(note)
    return out


FOUNDED = {"세종특별자치시": 2012, "계룡시": 2003, "증평군": 2003}


def founded_year(reg) -> int | None:
    return FOUNDED.get(reg.get("region_name"))


def not_yet_founded(reg, year, indicator) -> dict | None:
    born = founded_year(reg)
    if born is None or year is None or year >= born:
        return None
    where = indicator_result._display(reg)
    return {
        "status": "region_not_in_year",
        "indicator": indicator,
        "region": where,
        "reason": f"{josa(where, '은는')} {born}년에 생긴 지역이라 {year}년 자료가 없습니다.",
        "guide": f"{born}년부터의 연도로 다시 질문해 주세요.",
        "available_from": born,
        "final": True,
    }


def _not_yet(name, ind, reg, y1):
    born = founded_year(reg)
    if born is None or y1 >= born:
        return None
    return indicators._base(
        name,
        ind,
        "region_not_in_year",
        region=indicator_result._display(reg),
        reason=(
            f"{josa(indicator_result._display(reg), '은는')} "
            f"{born}년에 생긴 지역이라 {y1}년 자료가 없습니다."
        ),
        guide=f"{born}년부터의 연도로 다시 질문해 주세요.",
        available_from=born,
        final=True,
        notes=indicators._change_notes(reg["region_code"]),
    )
