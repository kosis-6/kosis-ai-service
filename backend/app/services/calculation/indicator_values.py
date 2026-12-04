"""조회·합계·비중·추이 등 계산 부품."""

from importlib import import_module

from app.services.calculation import computing
from app.services.calculation.values import combined_values, trend_values
from app.services.language.josa import josa
from app.services.presentation import wording
from app.services.qa.patterns import LATEST_KINDS, _josa, _ro
from app.services.statistics import indicators, lookup


def _left_out_note(name, start, year):
    """변화량 순위에서 뺀 지역의 안내: 생긴 해를 알면 그 까닭까지"""
    born = indicators.FOUNDED.get(name)
    if born and start < born <= year:
        why = f"{born}년에 생겨 {start}년 값이 없어"
    else:
        why = f"{start}년이나 {year}년 값이 없어"
    return f"{josa(name, '은는')} {why} 순위에서 뺐습니다"


def _decimals(v):
    text = repr(v)
    return len(text.split(".")[1]) if "." in text and "e" not in text else 0


def _difference(a, b):
    """두 값의 차이를 두 값의 소수 자리로 (14.65와 23.9의 차이가 9.249999999999998이 아니라 9.25)"""
    diff = a - b
    digits = max(_decimals(a), _decimals(b))
    return round(diff, digits) if digits else int(diff)


def _change_unit(q, result):
    """변화량의 단위: 사전 지표면 그 지표의 차이 단위, 아니면 %는 %p"""
    unit = result.get("unit", "")
    if sp := indicators.spec(q.get("indicator")):
        return lookup.diff_unit({**sp, "unit": unit})
    return "%p" if unit == "%" else unit


LIMIT_REASONS = {
    "causal_question": "원인이나 정책 효과는 통계 수치만으로 판단할 수 없어 답할 수 없습니다.",
    "prediction_question": "앞으로의 변화는 지금까지의 통계로 예측해 답할 수 없습니다.",
}


def _prediction_views(name):
    """예측 질문에 대신 볼 수 있는 것: 그 지표의 장래인구추계 · 달별 자료를 이름으로 알린다"""
    sp = indicators.spec(name or "") or {}
    projected = bool(sp.get("projection_sources")) or any(
        a.get("survey") == "장래인구추계" for a in sp.get("alt_sources") or []
    )
    if projected:
        text = (
            f" 미래 연도를 넣어 물으면 장래인구추계의 {_ro(sp['name'])} 답합니다"
            " (기본은 중위 추계, 가정에 따라 값이 다릅니다)."
        )
    else:
        text = " 미래 연도를 넣어 물으면 장래인구추계가 있는 지표는 추계값으로 답합니다."
    if sp.get("monthly_sources"):
        text += f" 최근 달별 {sp['name']}도 물어볼 수 있습니다."
    return text


def _limit_result(status, alternative):
    out = {"status": status, "reason": LIMIT_REASONS[status]}
    alt = wording._source_result(alternative) if alternative else {}
    if not alternative or alternative.get("status") != "ok" or not alt.get("source"):
        out["guide"] = (
            "궁금한 지표와 지역·기간을 넣어 다시 질문해 주세요 (예: 최근 10년 서울 출생아 수)."
        )
        return out
    name = alt.get("indicator") or "그 지표"
    where = alt.get("region") or ("시도별" if "ranking" in alt else "")
    what = (
        f"{where} {name}의 변화" if "series" in alt or "split" in alternative else f"{where} {name}"
    )
    out["guide"] = f"대신 {_josa(what.strip(), '은는')} 아래 통계표에서 확인할 수 있습니다."
    if status == "prediction_question":
        out["guide"] += _prediction_views(alt.get("indicator"))
    out.update({k: alt.get(k) for k in ("indicator", "region", "source", "basis", "tbl_id", "url")})
    return out


def _dynamic_fits(q):
    spec = q.get("dynamic_spec")
    if not spec or spec.get("name") != q.get("indicator"):
        return False
    if (after := spec.get("future_after")) is not None:
        years = [y for y in (q.get("year"), q.get("start_year"), q.get("end_year")) if y]
        if not years or min(years) <= after:
            return False
    norm = {"sex": lambda v: v or "계", "ages": lambda v: [list(a) for a in v] if v else None}
    return all(
        norm.get(k, lambda v: v)(q.get(k)) == norm.get(k, lambda v: v)(v)
        for k, v in (spec.get("fixed") or {}).items()
    )


def _value_instead(result, name):
    if result.get("status") == "ok":
        note = f"{_josa(name, '은는')} 나눠 볼 구성 항목이 없어 구성비 대신 값으로 답했습니다"
        for r in combined_values._leaves(result):
            r["notes"] = [*(r.get("notes") or []), note]
    return result


def _asked_years(q):
    if n := (q.get("asked") or {}).get("recent"):
        return n
    spans = [r.get("n") for r in q.get("time_refs") or [] if r.get("kind") == "span"]
    return spans[0] if spans and spans[0] else None


def _with_this_year(ind, region, sex, ages, end):
    try:
        _, spec = indicators._get_indicator(ind, ages)
        if spec is None or not indicators._years_of(spec)[2]:
            return end
        return max(end, indicators.latest_year([region], sex))
    except Exception:
        return end


def _compute_population(q, ind, kind, regions, year, sex, ages, hi):
    if ages and len(ages) > 1:
        return combined_values._combine(
            [_compute_population(q, ind, kind, regions, year, sex, [a], hi) for a in ages]
        )
    if kind == "composition":
        result = _compute_population(q, ind, "value", regions, year, sex, ages, hi)
        return _value_instead(result, ind)
    if kind in ("value", "trend", "compare") and not regions:
        regions = ["전국"]
    if kind == "compare" and len(regions) == 1:
        y0, y1 = q.get("start_year"), q.get("end_year")
        kind = "trend" if y0 and y1 and y0 != y1 else "value"
    if (q.get("asked") or {}).get("latest") and kind in ("value", "compare", "rank"):
        # 나란히 견줄 묶음이 여럿이면 모두에 값이 있는 해로 (grouped.py)
        year = indicators.latest_year(
            [] if kind == "rank" else q.get("side_by_side") or regions, sex
        )
    if q.get("born") and kind != "trend":
        point = {**q, "year": year, "end_year": None}
        ages = computing.born_ages(point, year)
        q["age_group"] = point.get("age_group")
    if kind == "value" and len(regions) > 1 and q.get("aggregate") == "sum":
        return combined_values._sum_regions(indicators.compare(ind, regions, year, sex, ages), q)
    if kind == "value":
        return indicators.value(ind, regions[0], year, sex, ages)
    if kind == "trend":
        asked = q.get("asked") or {}
        start, end = q.get("start_year") or hi - 5, q.get("end_year") or hi
        open_end = not q.get("end_year")
        if asked.get("recent"):
            start, end, open_end = hi - asked["recent"] + 1, hi, True
        elif asked.get("these_days") and not q.get("start_year"):
            start = hi - 4
        elif asked.get("from_start") and not q.get("start_year"):
            start = indicators._data_years()[0]
        if q.get("born"):
            return trend_values._cohort_trend(
                q, ind, start, end, lambda y, a: indicators.value(ind, regions[0], y, sex, a)
            )
        if open_end:
            end = _with_this_year(ind, regions[0], sex, ages, end)
            if (n := _asked_years(q)) and end > hi:
                out = indicators.trend(ind, regions[0], end - n + 1, end, sex, ages)
                series = out.get("series") or []
                if out.get("status") == "ok" and series and series[-1]["year"] == end:
                    return out
                end = hi
        return indicators.trend(ind, regions[0], start, end, sex, ages)
    if kind == "compare":
        return indicators.compare(ind, regions, year, sex, ages)
    if kind == "rank":
        return indicators.rank(
            ind,
            year,
            q.get("level") or "시도",
            q.get("sido"),
            q.get("top"),
            bool(q.get("ascending")),
            sex,
            ages,
            q.get("target"),
            within=q.get("within"),
        )
    return {"status": "parse_error", "reason": f"알 수 없는 질문 유형: {kind}"}


def _compute_lookup(q, sp, kind, regions, year, sex, ages):
    if kind == "composition" and not any(s.get("parts_dim") for s in sp["sources"]):
        result = _compute_lookup(q, sp, "value", regions, year, sex, ages)
        return _value_instead(result, sp["name"])
    latest = (q.get("asked") or {}).get("latest") and kind in LATEST_KINDS
    if (latest or kind == "composition") and not q.get("year"):
        last = trend_values._lookup_span(sp, regions[0] if regions else "전국", sex)[1]
        if last != 9999:
            year = last
    if q.get("born") and kind != "trend":
        point = {**q, "year": year, "end_year": None}
        ages = computing.born_ages(point, year)
        q["age_group"] = point.get("age_group")
    if not regions and kind in ("value", "trend", "compare", "composition"):
        if not sp.get("national", True):
            return {
                "status": "missing_region",
                "indicator": sp["name"],
                "reason": f"어느 지역의 {sp['name']}인지 질문에 없습니다. "
                "전국 합계는 지역 간 이동이 서로 상쇄되어 의미가 없습니다.",
            }
        regions = ["전국"]
    if kind == "compare" and len(regions) == 1:
        y0, y1 = q.get("start_year"), q.get("end_year")
        kind = "trend" if y0 and y1 and y0 != y1 and not q.get("months") else "value"
    if ages and len(ages) > 1:
        parts = [_compute_lookup(q, sp, kind, regions, year, sex, [a]) for a in ages]
        return combined_values._combine(parts)
    monthly_sex = sex
    if not any(s.get("by_sex") for s in sp["sources"]):
        sex = "계"
    if lookup.needs_split(sp, sex) and kind != "composition":
        parts = [_compute_lookup(q, sp, kind, regions, year, s, ages) for s in ("남", "여")]
        return combined_values._combine(parts)

    if q.get("dated_months"):
        if not regions or kind not in ("value", "compare", "trend"):
            return {
                "status": "band_mismatch",
                "indicator": sp["name"],
                "reason": "이 연월 범위는 지역별 합계로 조회할 수 있습니다.",
            }
        m0, m1 = q["months"]
        parts = [
            lookup.month_sum(
                sp,
                region,
                q["start_year"],
                m0,
                m1,
                monthly_sex,
                ages=ages,
                end_year=q["end_year"],
            )
            for region in regions
        ]
        for part in parts:
            if part.get("status") != "ok":
                part["final"] = True
        return combined_values._combine(parts, by="region") if len(parts) > 1 else parts[0]
    if kind == "composition":
        return lookup.composition(sp, regions[0], year, sex, ages, q.get("top"))
    if kind == "value" and q.get("aggregate") == "sum" and len(regions) > 1:
        return combined_values._sum_regions(lookup.compare(sp, regions, year, sex, ages), q)
    if kind == "value" and (months := q.get("months")) and len(regions) == 1:
        m0, m1 = months[:2]
        start_year, end_year = q.get("start_year"), q.get("end_year")
        if not (start_year and end_year):
            start_year = end_year = year
        monthly = lookup.month_sum(
            sp, regions[0], start_year, m0, m1, monthly_sex, ages=ages, end_year=end_year
        )
        if monthly is not None:
            return monthly
        r = lookup.value(sp, regions[0], year, sex, ages)
        if r.get("status") == "ok":
            computing._annual_note(r, sp["name"])
        return r
    if kind == "value":
        return lookup.value(sp, regions[0], year, sex, ages)
    if kind == "trend":
        return trend_values._lookup_trend(q, sp, regions[0], year, sex, ages)
    if kind == "compare":
        return lookup.compare(sp, regions, year, sex, ages)
    if kind == "rank":
        return lookup.rank(
            sp,
            year,
            q.get("level") or "시도",
            q.get("sido"),
            q.get("top"),
            bool(q.get("ascending")),
            sex,
            ages,
            q.get("target"),
            within=q.get("within"),
        )
    return {"status": "parse_error", "reason": f"알 수 없는 질문 유형: {kind}"}


_MOVED = {
    "MOVE_TABLE": "app.services.calculation.values.migration_values",
    "SEX_LABEL": "app.services.calculation.values.combined_values",
    "_add_extra_source": "app.services.calculation.values.trend_values",
    "_add_trend_facts": "app.services.calculation.values.trend_values",
    "_add_yearly_change": "app.services.calculation.values.trend_values",
    "_age_bands": "app.services.calculation.values.combined_values",
    "_cohort_trend": "app.services.calculation.values.trend_values",
    "_combine": "app.services.calculation.values.combined_values",
    "_common_year": "app.services.calculation.values.combined_values",
    "_compute_movement": "app.services.calculation.values.migration_values",
    "_larger_label": "app.services.calculation.values.combined_values",
    "_leaves": "app.services.calculation.values.combined_values",
    "_lookup_span": "app.services.calculation.values.trend_values",
    "_lookup_trend": "app.services.calculation.values.trend_values",
    "_movement_rank": "app.services.calculation.values.migration_values",
    "_pair_question": "app.services.calculation.values.combined_values",
    "_pairs_answered": "app.services.calculation.values.combined_values",
    "_period_tail": "app.services.calculation.values.trend_values",
    "_rank_by_change": "app.services.calculation.values.trend_values",
    "_route_value": "app.services.calculation.values.migration_values",
    "_routes_compared": "app.services.calculation.values.migration_values",
    "_sum_indicators": "app.services.calculation.values.combined_values",
    "_sum_pairs": "app.services.calculation.values.combined_values",
    "_sum_region_periods": "app.services.calculation.values.combined_values",
    "_sum_regions": "app.services.calculation.values.combined_values",
    "_sum_years": "app.services.calculation.values.combined_values",
    "_with_larger": "app.services.calculation.values.combined_values",
    "_years_text": "app.services.calculation.values.trend_values",
    "label_area": "app.services.calculation.values.combined_values",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
