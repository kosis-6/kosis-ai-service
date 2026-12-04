"""두 지표를 비교하거나 합산하고 계산 근거를 구성한다."""

from __future__ import annotations

import re

from app.core.stats_db import StatsNotLoadedError
from app.services.calculation import analysis, cross_indicator
from app.services.calculation.comparisons import cross_request
from app.services.language.josa import josa, ro
from app.services.statistics import catalog


def combine_value(
    c: cross_request.Cross, num: dict, den: dict, q: dict, *, different_years: bool = False
) -> dict:
    why = _mismatch(num, den, {**q, "type": "value"}, different_years=different_years) or (
        _part_of_whole(c, num, den)
    )
    if why:
        return cross_indicator._fail(
            c,
            f"{josa(c.num_label, '과와')} {josa(c.den_label, '을를')} {c.verb} 수 없습니다: {why}.",
        )
    if gap := _diff_basis(c, num, den):
        return _side_by_side(num, den, gap)
    out = _shell(c, num, den)
    out.update(region=num.get("region"), year=num.get("year"), sex=num.get("sex"))
    if different_years:
        out["period_label"] = f"{num['year']}년 · {den['year']}년"
    out["value"] = cross_indicator._calc(c, num.get("value"), den.get("value"))
    if different_years and out["value"] is None:
        return cross_indicator._fail(
            c, f"{josa(c.den_label, '이가')} 0이거나 자료가 없어 나눌 수 없습니다."
        )
    out["operands"] = [
        {
            "label": c.num_label,
            "value": num.get("value"),
            "unit": c.unit_of(c.num),
            "tbl_id": num.get("tbl_id"),
        },
        {
            "label": c.den_label,
            "value": den.get("value"),
            "unit": c.unit_of(c.den),
            "tbl_id": den.get("tbl_id"),
        },
    ]
    if c.form in ("diff", "sum"):
        out["op"] = "−" if c.form == "diff" else "+"
    elif c.scale != 100:
        out["scale"] = c.scale
    return out


def _change(series: list[dict], c: cross_request.Cross, raw: list[float] | None = None) -> dict:
    first, last = (raw[0], raw[-1]) if raw else (series[0]["value"], series[-1]["value"])
    if c.scale == 100:
        diff = analysis.point_change(first, last)
    else:
        diff = analysis.change(first, last)
    out = {
        "from_year": series[0]["year"],
        "to_year": series[-1]["year"],
        "diff": cross_indicator._round(diff),
        "diff_unit": "%p" if c.scale == 100 else c.unit,
    }
    if first:
        key = "relative_rate" if c.scale == 100 else "rate"
        out[key] = round(analysis.growth_rate(first, last), 1 if key == "relative_rate" else 2)
        if key == "rate":
            out["rate_unit"] = "%"
    years = series[-1]["year"] - series[0]["year"]
    if "rate" in out and years and first > 0 and last > 0:
        out["cagr"] = round(((last / first) ** (1 / years) - 1) * 100, 1)
    return out


def _part_of_whole(c: cross_request.Cross, num: dict, den: dict) -> str | None:
    if c.form != "within":
        return None
    if num.get("unit") and den.get("unit") and num.get("unit") != den.get("unit"):
        return f"단위가 달라({num.get('unit')}, {den.get('unit')}) 한쪽이 다른 쪽의 일부가 아닙니다"

    def values(r: dict) -> dict:
        if "value" in r:
            return {None: r["value"]}
        if "series" in r:
            return {row["year"]: row.get("value") for row in r["series"]}
        return {
            row["region"]: row.get("value") for row in (r.get("values") or r.get("ranking") or [])
        }

    whole = values(den)
    if any(
        part is not None and (total := whole.get(key)) is not None and part > total
        for key, part in values(num).items()
    ):
        return f"{c.num_label}이(가) {c.den}보다 커서 그 일부가 아닙니다"
    return None


def basis_gap(a: dict, b: dict, label_a: str, label_b: str) -> str | None:
    try:
        got = catalog.comparable(a.get("tbl_id"), b.get("tbl_id"))
    except StatsNotLoadedError:
        return None
    if got["comparable"] is not False:
        return None
    sa, sb = got["surveys"]
    return f"{josa(label_a, '은는')} {sa}, {josa(label_b, '은는')} {sb} 통계입니다. {got['reason']}"


def _diff_basis(c: cross_request.Cross, num: dict, den: dict) -> str | None:
    return basis_gap(num, den, c.num_label, c.den) if c.form == "diff" else None


def _side_by_side(num: dict, den: dict, gap: str) -> dict:
    last = {**den, "notes": [*(den.get("notes") or []), gap]}
    return {
        **{k: num.get(k) for k in ("source", "basis", "tbl_id", "url")},
        "status": "ok",
        "split": [num, last],
        "split_by": "indicator",
        "basis_gap": gap,
    }


def _mismatch(num: dict, den: dict, q: dict, *, different_years: bool = False) -> str | None:
    for p in (num, den):
        if p.get("scenario") or "추계" in str(p.get("basis") or ""):
            return "장래 추계 값은 나누지 않습니다"
    sex = q.get("sex") or "계"
    if any((p.get("sex") or "계") != sex for p in (num, den)):
        return f"{josa(_name(num, den, sex), '은는')} 성별로 나뉘어 있지 않습니다"
    if bool(num.get("as_of")) != bool(den.get("as_of")):
        return "한쪽은 최신 달 값이라 연간 값과 섞을 수 없습니다"
    if q.get("type") == "value":
        if not different_years and num.get("year") != den.get("year"):
            return f"두 값의 연도가 다릅니다 ({num.get('year')}년, {den.get('year')}년)"
        if num.get("region") != den.get("region"):
            return "두 값의 지역이 다릅니다"
    if q.get("type") in ("compare", "rank"):
        if num.get("year") != den.get("year"):
            return f"두 값의 연도가 다릅니다 ({num.get('year')}년, {den.get('year')}년)"
        key = "values" if q.get("type") == "compare" else "ranking"
        if {v["region"] for v in num.get(key) or []} != {v["region"] for v in den.get(key) or []}:
            return "두 값의 지역 목록이 다릅니다 (지역 단위가 다른 통계)"
    return None


def _name(num: dict, den: dict, sex: str) -> str:
    return next(p["indicator"] for p in (num, den) if (p.get("sex") or "계") != sex)


def _shell(c: cross_request.Cross, num: dict, den: dict) -> dict:
    extra = [
        {k: den.get(k) for k in ("source", "basis", "tbl_id", "url")},
        *(num.get("extra_sources") or []),
        *(den.get("extra_sources") or []),
    ]
    notes = [
        f"지표 사전에 없는 값이라 {ro(c.formula)} 계산했습니다",
        f"두 통계의 기준: {josa(c.num_label, '은는')} {num.get('basis')}, "
        f"{josa(c.den_label, '은는')} {den.get('basis')}",
        *_reference_note(c, num, den),
        *(num.get("notes") or []),
        *(n for n in den.get("notes") or [] if n not in (num.get("notes") or [])),
    ]
    return {
        "status": "ok",
        "indicator": c.name,
        "kind": "ratio" if c.scale == 100 else "value",
        "unit": c.unit,
        "diff_unit": "%p" if c.scale == 100 else c.unit,
        "digits": cross_indicator.DIGITS,
        "formula": c.formula,
        "source": num.get("source"),
        "basis": num.get("basis"),
        "tbl_id": num.get("tbl_id"),
        "url": num.get("url"),
        "extra_sources": [
            e for e in extra if e.get("source") and e.get("tbl_id") != num.get("tbl_id")
        ],
        "notes": notes,
        "method": "cross",
        "cross": c.as_dict(),
    }


POINT_DATE = re.compile(r"(\d{1,2})월\s*(\d{1,2})일(?!\s*~)(?:\s*기준)?\s*(?:\(|$|,)")


def _point_date(basis) -> str | None:
    text = str(basis or "")
    if "~" in text:
        return None
    m = POINT_DATE.search(text)
    return f"{int(m[1])}월 {int(m[2])}일" if m else None


def _reference_note(c: cross_request.Cross, num: dict, den: dict) -> list[str]:
    a, b = _point_date(num.get("basis")), _point_date(den.get("basis"))
    if a and b and a != b:
        return [
            f"두 값의 기준 시점이 다릅니다 ({c.num_label} {a}, {c.den} {b}). "
            "같은 날의 값이 아니라 비율은 근사값입니다"
        ]
    return []


def _sum_parts(parts: list[dict], kind: str) -> dict | None:
    a, b = parts

    def add(x, y):
        return None if x is None or y is None else x + y

    out = {
        **a,
        "indicator": f"{a.get('indicator')} + {b.get('indicator')}",
        "basis": a.get("basis")
        if a.get("basis") == b.get("basis")
        else f"{a.get('basis')} / {b.get('basis')}",
        "notes": [
            *(a.get("notes") or []),
            *(n for n in b.get("notes") or [] if n not in (a.get("notes") or [])),
        ],
        "extra_sources": [
            *(a.get("extra_sources") or []),
            *(
                [{k: b.get(k) for k in ("source", "basis", "tbl_id", "url")}]
                if b.get("tbl_id") != a.get("tbl_id")
                else []
            ),
            *(b.get("extra_sources") or []),
        ],
    }
    if kind == "value":
        out["value"] = add(a.get("value"), b.get("value"))
        return out if out["value"] is not None else None
    if kind == "trend":
        bv = {s["year"]: s.get("value") for s in b.get("series") or []}
        series = [
            {"year": s["year"], "value": add(s.get("value"), bv[s["year"]])}
            for s in a.get("series") or []
            if s["year"] in bv
        ]
        out["series"] = [s for s in series if s["value"] is not None]
        return out if out["series"] else None
    key = "values" if kind == "compare" else "ranking"
    bv = {v["region"]: v.get("value") for v in b.get(key) or []}
    rows = [
        {"region": v["region"], "value": add(v.get("value"), bv.get(v["region"]))}
        for v in a.get(key) or []
    ]
    out[key] = [r for r in rows if r["value"] is not None]
    return out if out[key] else None


def _compare_facts(vals: list[dict], unit: str, raw: dict | None = None) -> dict:

    def exact(v):
        return raw[v["region"]] if raw and raw.get(v["region"]) is not None else v["value"]

    vals = sorted(vals, key=exact, reverse=True)
    hi, lo = vals[0], vals[-1]
    out = {
        "values": vals,
        "highest": hi["region"],
        "lowest": lo["region"],
        "gap": cross_indicator._round(exact(hi) - exact(lo)),
        "gap_unit": "%p" if unit == "%" else unit,
    }
    if len(vals) == 2 and exact(vals[1]):
        a, b = vals
        out["ratio"] = {
            "a": a["region"],
            "b": b["region"],
            "value": round(exact(a) / exact(b), 2),
        }
    return out


def _rank_facts(vals: list[dict], num: dict, q: dict, raw: dict | None = None) -> dict:

    def exact(v):
        return raw[v["region"]] if raw and raw.get(v["region"]) is not None else v["value"]

    low_first = "낮은" in str(num.get("order") or "")
    ranked = sorted(vals, key=exact, reverse=not low_first)
    top = q.get("top") or len(ranked)
    return {
        "level": num.get("level"),
        "order": num.get("order"),
        "total_regions": len(ranked),
        "ranking": [{**v, "rank": i} for i, v in enumerate(ranked[:top], start=1)],
    }
