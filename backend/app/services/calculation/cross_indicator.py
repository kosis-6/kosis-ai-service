from __future__ import annotations

from importlib import import_module

from app.services.calculation.comparisons import cross_request, cross_result
from app.services.language.josa import josa
from app.services.statistics import indicators

COUNT_UNITS = {"명", "건", "세대", "가구"}


OFFICIAL = {
    ("총인구", "세대수", 1): "세대당 인구",
    ("출생아 수", "총인구", 1000): "조출생률",
    ("사망자 수", "총인구", 1000): "조사망률",
    ("혼인 건수", "총인구", 1000): "조혼인율",
    ("이혼 건수", "총인구", 1000): "조이혼율",
    ("이혼 건수", "혼인 건수", 100): "혼인 대비 이혼 건수 비율",
    ("등록외국인 수", "총인구", 100): "등록외국인 비율",
    ("다문화 출생아 수", "출생아 수", 100): "다문화 출생 비중",
    ("다문화 혼인 건수", "혼인 건수", 100): "다문화 혼인 비중",
    ("미혼 인구", "총인구", 100): "미혼 비율",
}


KINDS = ("value", "compare", "trend", "rank")


DIGITS = 2


def _fail(c: cross_request.Cross, reason: str) -> dict:
    return {"status": "missing_data", "indicator": c.name, "reason": reason, "guide": ""}


def _round(v):
    if v and abs(v) < 1:
        return float(f"{v:.3g}")
    return round(v, DIGITS)


def _div(a, b, scale):
    if a is None or b in (None, 0):
        return None
    return _round(a / b * scale)


def _calc_raw(c: cross_request.Cross, a, b):
    if a is None or b is None:
        return None
    if c.form == "diff":
        return a - b
    if c.form == "sum":
        return a + b
    return None if b == 0 else a / b * c.scale


def _calc(c: cross_request.Cross, a, b):
    v = _calc_raw(c, a, b)
    return None if v is None else _round(v)


def compute(q: dict, run) -> dict:
    c = cross_request.Cross(**q["cross"])
    kind = q.get("type")
    if kind not in KINDS:
        return _fail(c, "두 지표를 나눈 값은 값 · 비교 · 추이 · 순위로만 답할 수 있습니다.")
    if q.get("ages"):
        return _fail(c, "두 지표를 나눈 값은 연령 구간을 나눠 계산하지 않습니다.")
    base = {**q, "cross": None, "indicators": None}
    if kind in ("value", "trend") and not q.get("regions"):
        base["regions"] = ["전국"]
    if kind == "rank":
        base["top"] = None
    if c.operand_years:
        return _compute_year_operands(c, q, base, run)

    names = [*c.num_names, c.den]

    def both(extra: dict | None = None):
        extra = extra or {}
        return [run({**base, **extra, "indicator": name, "term": name}) for name in names]

    parts = both()
    if (
        kind in ("value", "rank", "compare")
        and all(p.get("status") == "ok" for p in parts)
        and (not q.get("year"))
    ):
        years = {p.get("year") for p in parts}
        if len({(p.get("year"), p.get("as_of")) for p in parts}) > 1:
            year = min(y for y in years if y is not None)
            if any(p.get("as_of") for p in parts):
                year = min(year, indicators._data_years()[1])
            asked = {**(q.get("asked") or {}), "latest": False}
            parts = both({"year": year, "asked": asked})
    for name, p in zip(names, parts, strict=True):
        if p.get("status") != "ok":
            out = dict(p)
            reason = out.get("reason") or ""
            out["reason"] = (
                f"{josa(c.name, '을를')} 계산하려면 {josa(name, '이가')} 필요합니다. {reason}"
            )
            out["reason"] = out["reason"].strip()
            return out
    *nums, den = parts
    return combine_parts(c, nums, den, q)


def _compute_year_operands(c: cross_request.Cross, q: dict, base: dict, run) -> dict:
    asked = {**(q.get("asked") or {}), "latest": False}
    rows = []
    for name, year in zip((c.num, c.den), c.operand_years, strict=True):
        value = run(
            {
                **base,
                "type": "value",
                "indicator": name,
                "term": name,
                "year": year,
                "asked": asked,
                "start_year": None,
                "end_year": None,
                "time_refs": None,
                "pairs": None,
            }
        )
        if (
            value.get("status") != "ok"
            or value.get("value") is None
            or value.get("year") != year
            or value.get("changed_condition")
        ):
            return _fail(c, f"{year}년 {name} 자료가 없어 계산할 수 없습니다.")
        rows.append(value)
    if rows[0].get("unit") != rows[1].get("unit"):
        return _fail(c, "두 연도의 값이 같은 단위가 아닙니다.")
    return cross_result.combine_value(c, *rows, q, different_years=True)


def combine_parts(c: cross_request.Cross, nums: list[dict], den: dict, q: dict) -> dict:
    kind = q.get("type")
    if len(nums) > 1:
        if why := cross_result._mismatch(nums[0], nums[1], q):
            return _fail(
                c, f"{josa(c.num, '과와')} {josa(c.plus, '을를')} 더할 수 없습니다: {why}."
            )
        num = cross_result._sum_parts(nums, kind)
        if num is None:
            return _fail(c, f"{josa(c.num, '과와')} {josa(c.plus, '을를')} 더할 값이 없습니다.")
    else:
        num = nums[0]
    if kind == "value":
        return cross_result.combine_value(c, num, den, q)
    if why := cross_result._mismatch(num, den, q) or cross_result._part_of_whole(c, num, den):
        return _fail(
            c, f"{josa(c.num_label, '과와')} {josa(c.den, '을를')} {c.verb} 수 없습니다: {why}."
        )
    if gap := cross_result._diff_basis(c, num, den):
        return cross_result._side_by_side(num, den, gap)
    out = cross_result._shell(c, num, den)
    if kind == "trend":
        dv = {s["year"]: s.get("value") for s in den.get("series") or []}
        raw = [
            (s["year"], _calc_raw(c, s.get("value"), dv[s["year"]]))
            for s in num.get("series") or []
            if s["year"] in dv
        ]
        raw = [(y, v) for y, v in raw if v is not None]
        series = [{"year": y, "value": _round(v)} for y, v in raw]
        if len(series) < 2:
            return _fail(
                c,
                f"{josa(c.num_label, '과와')} {josa(c.den, '이가')} "
                "함께 있는 연도가 두 해 이상 없습니다.",
            )
        out.update(region=num.get("region"), sex=num.get("sex"), series=series)
        out["change"] = cross_result._change(series, c, raw=[v for _, v in raw])
    else:
        key = "values" if kind == "compare" else "ranking"
        dv = {v["region"]: v.get("value") for v in den.get(key) or []}
        raw = {
            v["region"]: _calc_raw(c, v.get("value"), dv.get(v["region"]))
            for v in num.get(key) or []
        }
        vals = [{"region": r, "value": None if v is None else _round(v)} for r, v in raw.items()]
        if any(v["value"] is None for v in vals) or not vals:
            return _fail(c, "어떤 지역은 두 값 중 하나가 없습니다.")
        out.update(year=num.get("year"), sex=num.get("sex"))
        if kind == "compare":
            out.update(cross_result._compare_facts(vals, out["unit"], raw=raw))
        else:
            out.update(cross_result._rank_facts(vals, num, q, raw=raw))
    return out


_MOVED = {
    "Cross": "app.services.calculation.comparisons.cross_request",
    "_change": "app.services.calculation.comparisons.cross_result",
    "_compare_facts": "app.services.calculation.comparisons.cross_result",
    "_names_ratio": "app.services.calculation.comparisons.cross_request",
    "_number": "app.services.calculation.comparisons.cross_request",
    "_rank_facts": "app.services.calculation.comparisons.cross_result",
    "_reference_note": "app.services.calculation.comparisons.cross_result",
    "_right_phrase": "app.services.calculation.comparisons.cross_request",
    "_side": "app.services.calculation.comparisons.cross_request",
    "basis_gap": "app.services.calculation.comparisons.cross_result",
    "combine_value": "app.services.calculation.comparisons.cross_result",
    "detect": "app.services.calculation.comparisons.cross_request",
    "detect_partial": "app.services.calculation.comparisons.cross_request",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
