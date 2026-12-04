"""지표의 지역 순위·연령 구성·장래 추계를 계산한다."""

from __future__ import annotations

from app.services.calculation import analysis
from app.services.language.josa import josa
from app.services.statistics import indicators
from app.services.statistics.indicator import (
    indicator_catalog,
    indicator_components,
    indicator_periods,
    indicator_result,
)

DEFAULT_SCENARIO = "중위 추계"


AGE_GROUPS = [
    ("young", "유소년인구(0~14세)"),
    ("working", "생산연령인구(15~64세)"),
    ("old", "고령인구(65세 이상)"),
]


COMPOSITION = {
    "unit": "%",
    "formula": "항목별 인구 ÷ 총인구 × 100",
}


def composition(region, year, by="age", sex="계"):
    name, ind, regs, err = indicators._prepare("총인구", [region], year)
    if err:
        return err
    reg = regs[0]
    if bad := indicators._check(name, ind, reg, year, year):
        return bad
    code = reg["region_code"]
    total_comp = (
        indicators._components([code], year, year, "계" if by == "sex" else sex).get((year, code))
        or {}
    )
    if by == "sex":
        sex = "계"
        counts = {}
        for s in ("남", "여"):
            comp = indicators._components([code], year, year, s).get((year, code)) or {}
            counts[f"{s}자"] = (
                comp.get("total") if comp.get("as_of") == total_comp.get("as_of") else None
            )
    else:
        counts = {label: total_comp.get(key) for key, label in AGE_GROUPS}
    total = total_comp.get("total")
    if not total or None in counts.values():
        return indicators._base(
            "인구 구성",
            COMPOSITION,
            "missing_data",
            region=reg["display"],
            reason=f"{reg['display']} {year}년 인구 자료가 없습니다.",
        )
    shares = analysis.composition(counts, total)
    out = indicators._base(
        "인구 구성",
        COMPOSITION,
        region=reg["display"],
        year=year,
        sex=sex,
        by=by,
        total=int(total),
        parts=[
            {"label": label, "count": int(n), "share": round(shares[label], 2)}
            for label, n in counts.items()
        ],
    )
    return indicators._mark_monthly(out, total_comp.get("as_of"), year)


# 답이 보이는 값은 비중이 아니라 사람 수다
AGE_BANDS = "연령대별 인구"


AGE_BANDS_SPEC = {
    "unit": "명",
    "formula": "1세별 인구를 연령대마다 더함 (비중은 전체 인구로 나눈 값)",
}


OLDEST = 100  # 주민등록인구 표의 마지막 나이 칸 (100세 이상)


def _ages_of(code, year, sex):
    """한 지역 · 한 성별의 1세별 인구와 기준 시점 (연간 자료면 None)"""
    if month := indicator_periods._month_comps([code], sex, year, year).get((year, code)):
        return month.get("ages") or {}, f"{month['year']}년 {month['month']}월 말"
    rows = indicators._rows(
        "select age, sum(population) as n from population"
        " where age is not null and sex = ? and year = ? and region_code = ? group by age",
        [sex, year, code],
    )
    return {r["age"]: r["n"] for r in rows}, None


def age_bands(region, year, sexes=("계",), step=5):
    """연령대별 인구 → [성별마다 하나]. 남 · 여를 주면 인구 피라미드.
    계산할 수 없으면 그 이유를 담은 결과 하나"""
    name, ind, regs, err = indicators._prepare("총인구", [region], year)
    if err:
        return [err]
    reg = regs[0]
    if bad := indicators._check(name, ind, reg, year, year):
        return [bad]
    found = {sex: _ages_of(reg["region_code"], year, sex) for sex in sexes}
    if len({as_of for _, as_of in found.values()}) > 1 or not all(a for a, _ in found.values()):
        reason = f"{reg['display']} {year}년 연령별 인구 자료가 없습니다."
        return [
            indicators._base(
                AGE_BANDS, AGE_BANDS_SPEC, "missing_data", region=reg["display"], reason=reason
            )
        ]
    bands = [(lo, min(lo + step, OLDEST) - 1) for lo in range(0, OLDEST, step)]
    out = []
    for sex, (ages, as_of) in found.items():
        counts = {
            f"{lo}~{hi}세": sum(n for age, n in ages.items() if lo <= age <= hi) for lo, hi in bands
        }
        counts[f"{OLDEST}세 이상"] = sum(n for age, n in ages.items() if age >= OLDEST)
        total = sum(counts.values())
        shares = analysis.composition(counts, total)
        part = indicators._base(
            AGE_BANDS,
            AGE_BANDS_SPEC,
            region=reg["display"],
            year=year,
            sex=sex,
            by="age",
            total=int(total),
            parts=[
                {"label": label, "count": int(n), "share": round(shares[label], 2)}
                for label, n in counts.items()
            ],
        )
        out.append(indicators._mark_monthly(part, as_of, year))
    return out


def districts(region):
    """일반구가 있는 시면 그 일반구들(행정구역 코드: 시 코드 앞 4자리가 같은 '일반구'), 아니면 []"""
    reg = indicators.resolve_region(region) if isinstance(region, str) else region
    if reg.get("status") != "ok" or reg.get("kind") != "시군구":
        return []
    return indicators._rows(
        "select region_code, region_name from regions"
        " where kind = '일반구' and region_code like ? order by region_code",
        [reg["region_code"][:4] + "%"],
    )


# 시도 가운데 한 종류만 보는 순위 단위: 이름 끝으로 고른다 ('도' = 도 · 특별자치도, 특별시 ·
# 광역시 · 특별자치시는 빠진다). '시' 단위(전국 시군구 가운데 시)와 같은 방식이다
SIDO_KINDS = {"도": "%도", "광역시": "%광역시"}


RANK_LEVELS = ("시도", "시군구", "시", *SIDO_KINDS)


def sido_level(level) -> bool:
    """순위 대상이 시도인가 (시도 전체 또는 그 가운데 도 · 광역시)"""
    return level == "시도" or level in SIDO_KINDS


def rank_level(level) -> str:
    """순위 결과에 적을 단위 이름. 모르는 값은 실제로 순위를 매긴 단위(시군구)로 적는다:
    받은 값을 그대로 적으면 시군구 순위를 '도 순위'라고 말하게 된다"""
    return level if level in RANK_LEVELS else "시군구"


def rank_where(level, sido=None, within=None):
    if within:
        # 시 안의 일반구 목록 ('수원시 구별'): 범위를 그 시로 좁힌다
        w = indicators.resolve_region(within)
        if w["status"] != "ok":
            return w
        where = "r.kind = '일반구' and r.region_code like ?"
        return where, [w["region_code"][:4] + "%"], f"{w['display']} 구"
    if level == "시도":
        where, params, scope = "r.kind = '시도'", [], "시도"
    elif level in SIDO_KINDS:
        where, params, scope = (
            "r.kind = '시도' and r.region_name like ?",
            [SIDO_KINDS[level]],
            level,
        )
    elif level == "시":
        where, params, scope = "r.is_basic and r.region_name like '%시'", [], "시"
    else:
        where, params, scope = "r.is_basic", [], "시군구"
    if sido:
        s = indicators.resolve_region(sido)
        if s["status"] != "ok":
            return s
        where += " and r.sido_code = ?"
        params.append(s["region_code"])
        scope = f"{s['display']} {scope}"
    return where, params, scope


def rank(
    indicator,
    year,
    level="시도",
    sido=None,
    top=None,
    ascending=False,
    sex="계",
    ages=None,
    target=None,
    within=None,
):
    name, ind = indicator_catalog._get_indicator(indicator, ages)
    if name is None:
        return {
            "status": "unknown_indicator",
            "indicator": indicator,
            "supported": list(indicators.specs()),
        }
    if missing := indicator_components._area_missing(name, ind):
        return missing
    lo, hi, month_ok = indicators._years_of(ind)
    monthly = month_ok and year > hi
    if not lo <= year <= hi and not monthly:
        return indicators._base(
            name,
            ind,
            "out_of_range",
            reason=indicators._out_of_range_reason(lo, hi, ind),
            available_years=[lo, hi],
        )

    if sido and (
        gap := indicator_periods.not_yet_founded(indicators.resolve_region(sido), year, name)
    ):
        return gap
    cond = rank_where(level, sido, within)
    if isinstance(cond, dict):
        return {**cond, "indicator": name}
    where, params, _ = cond
    if monthly or indicator_periods._asked_month(ind):
        regs = indicators._rows(
            f"""
            select r.region_code, r.region_name, r.kind, r.sido_name
            from regions r
            where {where} and (r.valid_from is null or r.valid_from <= ?)
              and (r.valid_to is null or r.valid_to >= ?)
            order by r.region_code
        """,
            [*params, year, year],
        )
    else:
        regs = indicators._rows(
            f"""
            select distinct r.region_code, r.region_name, r.kind, r.sido_name
            from regions r join population p on p.region_code = r.region_code and p.year = ?
            where {where}
            order by r.region_code
        """,
            [year, *params],
        )
    if not regs:
        return indicators._base(
            name,
            ind,
            "missing_data",
            year=year,
            reason=f"{year}년에는 해당 지역 단위의 순위 자료가 없습니다.",
        )
    comps = indicators._components(
        [r["region_code"] for r in regs], year, year, sex, ind.get("band"), ind.get("area"), ind
    )
    if monthly and not any(c.get("as_of") for c in comps.values()):
        return indicators._base(
            name,
            ind,
            "out_of_range",
            reason=indicators._out_of_range_reason(lo, hi, ind),
            available_years=[lo, hi],
        )
    items, missing = [], []
    for reg in regs:
        comp = comps.get((year, reg["region_code"]))
        v = ind["calc"](comp) if comp else None
        if v is not None:
            items.append(
                {"region": indicator_result._display(reg), "value": indicator_result._r(v, ind)}
            )
        else:
            missing.append(indicator_result._display(reg))
    items = analysis.rank_rows(items, descending=not ascending)
    notes = indicator_result._optional(indicator_components._area_note(comps, year))
    if missing:
        shown = ", ".join(missing[:5]) + (f" 외 {len(missing) - 5}곳" if len(missing) > 5 else "")
        notes.append(f"자료를 받지 못한 {len(missing)}곳은 순위에서 빠졌습니다 ({shown})")
    out = indicators._base(
        name,
        ind,
        year=year,
        sex=sex,
        level="구" if within else rank_level(level),
        order="낮은 순" if ascending else "높은 순",
        total_regions=len(items),
        ranking=items[:top] if top else items,
        notes=notes,
    )
    if missing:
        out["missing_regions"] = missing  # 값이 없어 순위에서 빠진 지역 (복합 계산의 합계 안내)
    if target:
        t = indicators.resolve_region(target, year)
        if t["status"] == "ok":
            hit = next((it for it in items if it["region"] == t["display"]), None)
            out["target"] = {
                "region": t["display"],
                "rank": hit["rank"] if hit else None,
                "value": hit["value"] if hit else None,
            }
    as_of = next((c["as_of"] for c in comps.values() if c.get("as_of")), None)
    return indicators._mark_monthly(out, as_of, year, ind)


def projection_code(name, ind):
    """장래추계 표(PROJ_TABLE)에서 이 지표의 칸(c3). 코드의 지표 정의에 없으면 지표 사전이 적어 둔
    장래인구추계 출처(alt_sources)의 칸을 쓴다 (노년부양비 · 성비 · 중위연령도 미래 연도를
    추계값으로 답하게: 추계 칸은 사전 한 곳에서 관리)"""
    if code := ind.get("projection_c3"):
        return code
    for alt in (indicators.spec(name) or {}).get("alt_sources") or []:
        if alt.get("survey") == "장래인구추계" and alt.get("table") == indicators.PROJ_TABLE:
            if code := (alt.get("filters") or {}).get("c3_id"):
                return code
    return None


def projection(indicator, region, year, scenario=DEFAULT_SCENARIO):
    name, ind = indicator_catalog._get_indicator(indicator)
    if name is None or projection_code(name, ind) is None:
        return {
            "status": "unknown_indicator",
            "indicator": indicator,
            "supported": list(indicators.INDICATORS),
        }
    reg = indicators.resolve_region(region, year)
    if reg["status"] != "ok":
        return {**reg, "indicator": name}
    rows = indicators._rows(
        """
        select year, value, unit, is_projection from facts
        where tbl_id = ? and region_code = ? and c3_id = ? and year = ? and scenario = ?
              and not is_missing
    """,
        [indicators.PROJ_TABLE, reg["region_code"], projection_code(name, ind), year, scenario],
    )
    if not rows:
        span = indicators._rows(
            "select min(year) as lo, max(year) as hi from facts where tbl_id = ? and scenario = ?",
            [indicators.PROJ_TABLE, scenario],
        )[0]
        return {
            "status": "out_of_range",
            "indicator": name,
            "region": reg["display"],
            "reason": f"장래인구추계도 {span['hi']}년까지만 있어 {year}년 값은 없습니다.",
            "available_years": [span["lo"], span["hi"]],
        }
    r = rows[0]
    notes = [
        "주민등록인구와 기준(시점, 외국인 포함 여부)이 달라 실적과 직접 이어서 비교하지 않습니다.",
    ]
    notes += [
        n["description"]
        for n in indicators._catalog_rows(
            """
        select description from region_notes
        where tbl_id = ? and region_code = ? and (year is null or year = ?)
    """,
            [indicators.PROJ_TABLE, reg["region_code"], year],
        )
    ]
    if reg.get("valid_to") is not None and year > reg["valid_to"]:
        notes.append(
            f"{josa(reg['display'], '은는')} {reg['valid_to']}년 이후 행정구역이 바뀌었습니다. "
            "추계값은 2022년 기준 추계 당시의 행정구역 기준입니다."
        )
        notes += indicators._change_notes(reg["region_code"])
    return {
        "status": "ok",
        "indicator": name,
        "region": reg["display"],
        "year": year,
        "value": r["value"],
        "unit": r["unit"],
        "is_projection": r["is_projection"],
        "scenario": scenario,
        "source": indicators.PROJ_SOURCE,
        "basis": indicators.PROJ_BASIS,
        "tbl_id": indicators.PROJ_TABLE,
        "url": indicators.kosis_url(indicators.PROJ_TABLE),
        "notes": notes,
    }
