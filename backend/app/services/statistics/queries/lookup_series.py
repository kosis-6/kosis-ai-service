"""표의 기간별 추이·비교·순위·구성을 조회한다."""

from __future__ import annotations

import re

from app.services.calculation import analysis
from app.services.language.josa import josa
from app.services.statistics import indicators as ind_mod
from app.services.statistics import lookup
from app.services.statistics.queries import lookup_cells, lookup_metadata, lookup_prepare


def _spans(spec, level, y0, y1, sex):
    spans, covered = [], set()
    for s in lookup_metadata._sources_for_sex(spec, sex):
        if s.get("national_only") and level != "전국":
            continue
        if lookup.LEVELS[s["level"]] < lookup.LEVELS[level]:
            continue
        eff = lookup_metadata._effective(s, sex)
        if eff is None:
            continue
        lo, hi = lookup._years(eff)
        if lo is None or hi is None:
            continue
        years = [y for y in range(max(lo, y0), min(hi, y1) + 1) if y not in covered]
        if years:
            spans.append((eff, min(years), max(years)))
            covered.update(years)
    return spans


def _source_info(src):
    tbl = lookup._table(src["table"])
    return {
        "source": f"{tbl['org_nm']}, {tbl['tbl_nm']} ({src['table']})",
        "basis": tbl["basis"] or "KOSIS 공표 값",
        "tbl_id": src["table"],
        "url": ind_mod.kosis_url(src["table"]),
    }


def _trend_series(spec, regs, start_year, end_year, sex, ages, out_of_range, whole=None):
    """지역마다 연도별 값을 계산한다.

    Args:
        spec: 지표 정의.
        regs: 지역 목록.
        start_year: 시작 연도.
        end_year: 끝 연도.
        sex: 성별.
        ages: 연령 구간.
        out_of_range: 자료가 없는 기간일 때 쓸 결과.
        whole: 한 지역처럼 묶어 계산할 지역들(RegionSet).

    Returns:
        연도별 값을 담은 결과.
    """
    spans = _spans(spec, lookup_prepare._level(regs), start_year, end_year, sex)
    codes = [r["region_code"] for r in regs]
    if len(spans) < 2:
        return {**out_of_range, "region": ", ".join(r["display"] for r in regs)}
    if whole and not all(lookup_prepare._additive(spec, s) for s, _, _ in spans):
        return lookup_prepare._not_additive(spec, whole)
    spans.sort(key=lambda s: s[1])
    vals, notes, label = {}, [], ""
    by_note = {}
    for src, a, b in spans:
        try:
            age_codes, label, age_notes = lookup_prepare._ages(src, ages)
        except lookup.AgeMismatch:
            return {
                "status": "unknown_indicator",
                "indicator": spec["name"],
                "reason": josa(spec["name"], "은는")
                + " 질문한 연령 구간으로 나눈 자료가 없습니다.",
            }
        parts: dict = {}
        got = lookup._fetch(src, codes, a, b, age_codes, parts)
        if whole:
            _, _, got = lookup_cells._as_one(spec, src, whole, regs, got, parts)
        vals.update({k: v for k, v in got.items() if k not in vals})
        notes += [n for n in age_notes if n not in notes]
        if src.get("note") and src is not spans[-1][0]:
            lo, hi = by_note.get(src["note"], (a, b))
            by_note[src["note"]] = (min(lo, a), max(hi, b))
    notes += [f"{a}~{b}년: {n}" if a != b else f"{a}년: {n}" for n, (a, b) in by_note.items()]
    last = spans[-1][0]
    earlier = [_source_info(s) for s, _, _ in spans[:-1]]
    return last, label, notes, vals, earlier


def trend(spec, region, start_year, end_year, sex="계", ages=None):
    names = ind_mod.member_names(region)
    prep = lookup._prepare(spec, names, start_year, end_year, sex, ages)
    earlier = []
    if isinstance(prep, dict):
        if prep.get("status") != "out_of_range":
            return prep
        regs = lookup._resolve(spec, names, end_year)
        if isinstance(regs, dict):
            return regs
        whole = region if isinstance(region, ind_mod.RegionSet) else None
        joined = _trend_series(spec, regs, start_year, end_year, sex, ages, prep, whole)
        if isinstance(joined, dict):
            return joined
        src, label, notes, vals, earlier = joined
        notes += [r["note"] for r in regs if r.get("note")]
        shown = region.name if isinstance(region, ind_mod.RegionSet) else regs[0]["display"]
    else:
        regs, src, age_codes, label, notes = prep
        if isinstance(region, ind_mod.RegionSet) and not lookup_prepare._additive(spec, src):
            return lookup_prepare._not_additive(spec, region)
        parts: dict = {}
        vals = lookup._fetch(
            src, [r["region_code"] for r in regs], start_year, end_year, age_codes, parts
        )
        _, shown, vals = lookup_cells._as_one(spec, src, region, regs, vals, parts)
    series = [
        {"year": y, "value": lookup_prepare._round(v, spec)}
        for (y, _), v in sorted(vals.items())
        if v is not None
    ]
    if len(series) < 2:
        return lookup._base(
            spec,
            src,
            "missing_data",
            label=label,
            region=shown,
            reason=f"{shown} {start_year}~{end_year}년 {spec['name']} 자료가 부족합니다.",
        )
    raw = [v for (_, _), v in sorted(vals.items()) if v is not None]
    first, last = raw[0], raw[-1]
    k = lookup.kind_of(spec)
    change = {
        "from_year": series[0]["year"],
        "to_year": series[-1]["year"],
        "diff": lookup_prepare._round(lookup_prepare._diff(first, last, spec), spec),
        "diff_unit": lookup.diff_unit(spec),
    }
    if k == "count" and first:
        change["rate"] = round(analysis.growth_rate(first, last), 2)
        change["rate_unit"] = "%"
    elif k in ("value", "ratio") and first:
        change["rate"] = round(analysis.growth_rate(first, last), 2)
        change["rate_unit"] = "%"
    years = series[-1]["year"] - series[0]["year"]
    if "rate" in change and change["diff_unit"] != "%p" and years and first > 0 and last > 0:
        change["cagr"] = round(((last / first) ** (1 / years) - 1) * 100, 1)
    return lookup._base(
        spec,
        src,
        label=label,
        region=shown,
        sex="계" if src.get("label") else sex,
        series=series,
        change=change,
        notes=notes
        + list(
            dict.fromkeys(
                n
                for r in regs
                for n in ind_mod._change_notes(r["region_code"], start_year, end_year)
            )
        ),
        **({"extra_sources": earlier} if earlier else {}),
    )


def compare(spec, regions, year, sex="계", ages=None):
    prep = lookup._prepare(spec, regions, year, year, sex, ages)
    if isinstance(prep, dict):
        return prep
    regs, src, age_codes, label, notes = prep
    vals = lookup._fetch(src, [r["region_code"] for r in regs], year, year, age_codes)
    values = [
        {
            "region": r["display"],
            "value": lookup_prepare._round(vals.get((year, r["region_code"])), spec),
        }
        for r in regs
    ]
    raw = {r["display"]: vals.get((year, r["region_code"])) for r in regs}
    in_order = [raw[r["display"]] for r in regs]
    values.sort(key=lambda x: (raw[x["region"]] is None, -(raw[x["region"]] or 0)))
    valid = [x for x in values if x["value"] is not None]
    gap = (
        lookup_prepare._diff(raw[valid[-1]["region"]], raw[valid[0]["region"]], spec)
        if len(valid) >= 2
        else None
    )
    out = lookup._base(
        spec,
        src,
        label=label,
        year=year,
        sex="계" if src.get("label") else sex,
        values=values,
        highest=valid[0]["region"] if valid else None,
        lowest=valid[-1]["region"] if valid else None,
        gap=lookup_prepare._round(gap, spec),
        gap_unit=lookup.diff_unit(spec),
        notes=notes,
    )
    if len(in_order) == 2 and None not in in_order and in_order[1]:
        out["ratio"] = {
            "a": regs[0]["display"],
            "b": regs[1]["display"],
            "value": round(analysis.times(in_order[0], in_order[1]), 2),
        }
    return out


def rank(
    spec,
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
    sido_source = ind_mod.sido_level(level) and not sido
    src, err = lookup._pick(spec, "시도" if sido_source else "시군구", year, year, sex)
    if err:
        return err
    try:
        age_codes, label, notes = lookup_prepare._ages(src, ages)
    except lookup.AgeMismatch:
        return {
            "status": "unknown_indicator",
            "indicator": spec["name"],
            "reason": f"{josa(spec['name'], '은는')} 질문한 연령 구간으로 나눈 자료가 없습니다.",
        }
    cond = ind_mod.rank_where(level, sido, within)
    if isinstance(cond, dict):
        return {**cond, "indicator": spec["name"]}
    where, params, scope = cond
    regs = lookup._rows(
        f"""
        select distinct r.region_code, r.region_name, r.kind, r.sido_name
        from regions r where {where}
          and (r.valid_from is null or r.valid_from <= ?)
          and (r.valid_to is null or r.valid_to >= ?)
        order by r.region_code
    """,
        [*params, year, year],
    )
    if not regs:
        return {
            "status": "missing_data",
            "indicator": spec["name"],
            "reason": f"{year}년 {scope or level} 순위를 매길 지역이 없습니다.",
        }
    vals = lookup._fetch(src, [r["region_code"] for r in regs], year, year, age_codes)
    items = []
    for reg in regs:
        v = vals.get((year, reg["region_code"]))
        if v is not None:
            items.append({"region": ind_mod._display(reg), "value": lookup_prepare._round(v, spec)})
    items = analysis.rank_rows(items, descending=not ascending)
    out = lookup._base(
        spec,
        src,
        label=label,
        year=year,
        sex="계" if src.get("label") else sex,
        level=scope,
        order="낮은 순" if ascending else "높은 순",
        total_regions=len(items),
        ranking=items[:top] if top else items,
        notes=notes,
    )
    if target:
        t = ind_mod.resolve_region(target, year)
        if t["status"] == "ok":
            hit = next((it for it in items if it["region"] == t["display"]), None)
            out["target"] = {
                "region": t["display"],
                "rank": hit["rank"] if hit else None,
                "value": hit["value"] if hit else None,
            }
    return out


def composition(spec, region, year, sex="계", ages=None, top=None):
    prep = lookup._prepare(spec, [region], year, year, sex, ages)
    if isinstance(prep, dict):
        return prep
    (reg,), src, age_codes, label, notes = prep
    if "parts_dim" not in src:
        return lookup._base(
            spec,
            src,
            "missing_data",
            label=label,
            region=reg["display"],
            reason=f"{reg['display']} {year}년 {spec['name']}의 구성 자료가 없습니다.",
        )
    dim = src["parts_dim"]
    code = reg["region_code"]
    filters = {k: v for k, v in src.get("filters", {}).items() if k != f"{dim}_id"}
    rows = lookup._sum(src, [code], year, year, "item_id", filters, age_codes, group_dim=dim)
    by_code = {part: v for (_, _, part), v in rows.items()}
    names = dict(lookup._dim_labels(src["table"], dim))
    total = by_code.get(src["parts_total"])
    if src.get("parts"):
        groups = {lbl: codes for lbl, codes in src["parts"].items()}
    else:
        codes = [c for c in names if c != src["parts_total"]]
        if src.get("leaf_only"):
            codes = [c for c in codes if not any(o != c and o.startswith(c) for o in codes)]
        skip = set(src.get("exclude_labels", []))
        groups = {names[c]: [c] for c in codes if names[c] not in skip}
    parts = []
    for lbl, codes in groups.items():
        vals = [by_code.get(c) for c in codes if by_code.get(c) is not None]
        if vals:
            parts.append({"label": lbl, "count": int(sum(vals))})
    if not total or not parts:
        return lookup._base(
            spec,
            src,
            "missing_data",
            label=label,
            region=reg["display"],
            reason=f"{reg['display']} {year}년 {spec['name']} 자료가 없습니다.",
        )
    shares = analysis.composition({p["label"]: p["count"] for p in parts}, total)
    for p in parts:
        p["share"] = round(shares[p["label"]], 2)
    if not src.get("parts"):
        parts.sort(key=lambda p: -p["count"])
    item_cond, item_keys = lookup._in(
        "v.item_key", src["table"], 0, [lookup_metadata._items(src)[0]]
    )
    unit = lookup._rows(
        "select mode() within group (order by u.name) as u"
        " from stat_value v join stat_unit u using (unit_key)"
        f" where v.tbl_key = ? and v.{lookup.YEARLY} and {item_cond}",
        [lookup._tbl_key(src["table"]), *item_keys],
    )[0]["u"]
    subject = label + re.sub(r"\s*구성$", "", spec["name"])
    return lookup._base(
        spec,
        src,
        label=label,
        region=reg["display"],
        year=year,
        sex=sex,
        by=subject,
        subject=subject,
        count_unit=unit or "명",
        total=int(total),
        parts=parts[:top] if top else parts,
        notes=notes,
    )
