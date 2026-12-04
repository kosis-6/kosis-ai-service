"""지표 계산 결과의 단위, 출처와 유의 사항을 구성한다."""

from __future__ import annotations

from app.core.stats_db import StatsTableMissing
from app.services.calculation import analysis
from app.services.language.josa import josa
from app.services.statistics import indicators, population_latest
from app.services.statistics.indicator import (
    indicator_catalog,
    indicator_components,
    indicator_groups,
    indicator_regions,
)


def times_text(name: str, value) -> str:
    """100명당 지표의 배수 문장 (INDICATORS 의 times). 없으면 빈 문자열"""
    times = indicators.INDICATORS.get(name, {}).get("times")
    if not times or value is None:
        return ""
    return times.format(value=f"{value / 100:,.1f}")


def _div(a, b):
    return analysis.share(a, b) if a is not None and b else None


def _diff(base, current, kind):
    return (analysis.point_change if kind == "ratio" else analysis.change)(base, current)


def _diff_unit(ind):
    return ind.get("diff_unit") or indicators.DIFF_UNIT[ind["kind"]]


def _round(v, kind, digits=2):
    if v is None:
        return None
    return int(v) if kind == "count" else round(v, digits)


def _operand(v):
    if v is None:
        return None
    return int(v) if float(v).is_integer() else round(v, 2)


def _r(v, ind):
    return _round(v, ind["kind"], ind.get("digits", 2))


def _data_years():
    r = indicators._rows("select min(year) as lo, max(year) as hi from population")[0]
    return r["lo"], r["hi"]


def _base(name, ind, status="ok", **extra):
    out = {
        "status": status,
        "indicator": name,
        "kind": ind.get("kind"),
        "unit": ind["unit"],
        "formula": ind["formula"],
        "source": indicators.POP_SOURCE,
        "basis": indicators.POP_BASIS,
        "tbl_id": indicators.POP_TABLE,
        "url": indicators.kosis_url(indicators.POP_TABLE),
    }
    if ind.get("households"):
        out["extra_sources"] = [
            {
                "source": indicators.HH_SOURCE,
                "basis": indicators.HH_BASIS,
                "tbl_id": indicators.HH_TABLE,
                "url": indicators.kosis_url(indicators.HH_TABLE),
            }
        ]
    if ind.get("foreigners"):
        out["extra_sources"] = [
            {
                "source": indicators.FOREIGN_SOURCE,
                "basis": indicators.FOREIGN_BASIS,
                "tbl_id": indicators.FOREIGN_TABLE,
                "url": indicators.KOSIS_URL.format(
                    org_id=indicators.FOREIGN_ORG, tbl_id=indicators.FOREIGN_TABLE
                ),
            }
        ]
    if ind.get("area"):
        out["extra_sources"] = [
            {
                "source": indicators.AREA_SOURCE,
                "basis": indicators.AREA_BASIS,
                "tbl_id": indicators.AREA_TABLE,
                "url": indicators.KOSIS_URL.format(
                    org_id=indicators.AREA_ORG, tbl_id=indicators.AREA_TABLE
                ),
            }
        ]
    out.update(extra)
    if (note := (indicators.specs().get(name) or {}).get("note")) and status in (
        "ok",
        "out_of_range",
    ):
        notes = list(out.get("notes") or [])
        if note not in notes:
            out["notes"] = [*notes, note]
    return out


def _display(reg):
    name = indicator_regions._base_name(reg["region_name"])
    if reg["kind"] in ("전국", "시도") or not reg.get("sido_name"):
        return name
    if name == indicator_regions._base_name(reg["sido_name"]):
        # 시도와 이름이 같은 기초 단위(세종특별자치시 36110)는 한 번만
        return name
    if reg["kind"] == "일반구":
        city = indicators._rows(
            "select region_name from regions where kind = '시군구' and region_code = ?",
            [reg["region_code"][:4] + "0"],
        )
        if city:
            return (
                f"{reg['sido_name']} {indicator_regions._base_name(city[0]['region_name'])} {name}"
            )
    return f"{reg['sido_name']} {name}"


def _change_notes(region_code, y0=None, y1=None):
    notes = []
    for ch in indicators._rows(
        "select year, description, region_codes from region_changes order by year"
    ):
        if y0 is not None and not (y0 < ch["year"] <= y1):
            continue
        codes = ch["region_codes"].split(",")
        if region_code in codes:
            hit = True
        elif len(region_code) == 2 and region_code != "00":
            sidos = {c[:2] for c in codes}
            hit = len(sidos) > 1 and region_code in sidos
        else:
            hit = False
        if hit:
            notes.append(f"{ch['year']}년: {ch['description']}")
    return notes


def _catalog_rows(sql, params=()):
    try:
        return indicators._rows(sql, params)
    except StatsTableMissing:
        return []


def _series_break_notes(y0, y1):
    rows = indicators._catalog_rows(
        """
        select year, description from series_breaks
        where tbl_id = ? and year > ? and year <= ? order by year
    """,
        [indicators.POP_TABLE, y0, y1],
    )
    return [f"{r['year']}년: {r['description']}" for r in rows]


def _out_of_range_reason(lo, hi, ind=None):
    if (ind or {}).get("foreigners"):
        return f"등록외국인(법무부) 자료가 {lo}~{hi}년(연간)만 있어 이 기간만 계산할 수 있습니다."
    reason = f"수집된 주민등록인구 자료는 {lo}~{hi}년(연간)만 있습니다."
    if m := population_latest.components("00"):
        return reason + f" KOSIS 원표에는 {m['year']}년 {m['month']}월(월별)까지 자료가 있습니다."
    rows = indicators._catalog_rows(
        "select latest_available from table_notes where tbl_id = ?", [indicators.POP_TABLE]
    )
    if rows and rows[0]["latest_available"]:
        reason += f" KOSIS 원표에는 {rows[0]['latest_available']}까지 자료가 있습니다."
    return reason


def _check(name, ind, reg, y0, y1, *, monthly_available=None):
    if (out := indicators._not_yet(name, ind, reg, y1)) is not None:
        return out
    lo, hi, month_ok = indicators._years_of(ind)
    if monthly_available is None and month_ok and y1 > hi and y0 >= lo:
        monthly_available = indicators._monthly(reg["region_code"], "계", y1, ind)
    monthly = month_ok and y1 > hi and y0 >= lo and monthly_available
    if not monthly and (y0 < lo or y1 > hi):
        out = indicators._base(
            name,
            ind,
            "out_of_range",
            region=_display(reg),
            reason=indicators._out_of_range_reason(lo, hi, ind),
            available_years=[lo, hi],
        )
        # 장래추계 대안은 끝만 미래로 넘을 때만: 시작이 수록 기간보다 앞서면('2000년부터 지금까지')
        # 미래 값이 물은 것이 아니라 그 앞 해가 없는 것이다. 그때는 대안을 붙이지 않아 앞 해가 있는
        # 통계표를 찾게 둔다 (11/30 #291 S-21: '2000년과 최근'이 2026년 장래추계로 답했다)
        projected = indicator_groups.projection_code(name, ind) is not None
        if y1 > hi and y0 >= lo and reg["kind"] in ("전국", "시도") and projected:
            proj = indicators.projection(name, reg["region_code"], y1)
            if proj["status"] == "ok":
                out["suggestion"] = proj
            elif proj.get("available_years"):
                out["reason"] += " " + proj["reason"]
                out["available_years"] = proj["available_years"]
        elif y0 > hi and reg.get("sido_code") and projected:
            proj = indicators.projection(name, reg["sido_code"], y1)
            if proj["status"] == "ok":
                out.update(
                    status="prediction_question",
                    reason=f"{_display(reg)}의 {y1}년 값은 아직 없는 미래 값이고, "
                    "장래인구추계는 시도 단위까지만 있어 답할 수 없습니다.",
                    suggestion=proj,
                    sub_future=True,
                )
        return out
    vf, vt = reg.get("valid_from"), reg.get("valid_to")
    if (vf is not None and y0 < vf) or (vt is not None and y1 > vt):
        if vf is not None and vt is not None:
            period = f"{vf}~{vt}년에만"
        elif vf is not None:
            period = f"{vf}년부터"
        else:
            period = f"{vt}년까지"
        return indicators._base(
            name,
            ind,
            "region_not_in_year",
            region=_display(reg),
            reason=f"{josa(_display(reg), '은는')} {period} 있는 지역입니다.",
            notes=indicators._change_notes(reg["region_code"]),
        )
    return None


def _prepare(indicator, region_names, year=None, ages=None):
    name, ind = indicator_catalog._get_indicator(indicator, ages)
    if name is None:
        return (
            None,
            None,
            None,
            {
                "status": "unknown_indicator",
                "indicator": indicator,
                "supported": list(indicators.specs()),
            },
        )
    if missing := indicator_components._area_missing(name, ind):
        return name, ind, None, missing
    regions = []
    for rn in region_names:
        reg = indicators.resolve_region(rn, year, sigungu=True)
        if reg["status"] == "ambiguous_region" and indicator_regions._all_sido(
            r for r in region_names if r != rn
        ):
            reg = indicators.resolve_region(rn, year)
        if reg["status"] != "ok":
            return name, ind, None, {**reg, "indicator": name}
        regions.append(indicators.in_year(reg, year))
    return name, ind, regions, None


def _optional(note):
    return [note] if note else []
