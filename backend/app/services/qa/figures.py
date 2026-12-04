"""조회·합계·비중·추이 등 계산 부품."""

from datetime import date

from app.services import analysis, flow, indicators, lookup, timeref
from app.services.josa import josa
from app.services.qa import computing, wording
from app.services.qa.patterns import LATEST_KINDS, MOVE_REASONS, _josa, _ro
from app.services.retrieval import slots


def _rank_by_change(q, hi):
    year = q.get("year") or hi
    n = (q.get("asked") or {}).get("recent") or 0
    # 질문의 시작 해('2015년 대비 2024년')가 있으면 그 해부터
    asked_start = q.get("start_year") if (q.get("start_year") or year) < year else None
    start = q.get("change_from") or asked_start or year - (n - 1 if n > 1 else 1)
    base = {**q, "rank_by": None, "top": None, "type": "rank", "start_year": None, "end_year": None}
    base.pop("change_from", None)
    base["asked"] = {k: v for k, v in (q.get("asked") or {}).items() if k != "recent"}
    now, before = (
        computing.compute({**base, "year": year}),
        computing.compute({**base, "year": start}),
    )
    for part in (now, before):
        if part.get("status") != "ok":
            return part
    prev = {r["region"]: r.get("value") for r in before.get("ranking") or []}
    rows = [
        {
            "region": r["region"],
            "value": _difference(r["value"], prev[r["region"]]),
            "from": prev[r["region"]],
            "to": r["value"],
        }
        for r in now.get("ranking") or []
        if r.get("value") is not None and prev.get(r["region"]) is not None
    ]
    # 두 해 중 한 해 값이 없는 지역은 순위에서 빼되 말없이 빼지 않는다 (세종의 2010년 등)
    kept = {r["region"] for r in rows}
    left = [
        name
        for name in dict.fromkeys([r["region"] for r in now.get("ranking") or []] + list(prev))
        if name not in kept
    ]
    decrease = q["rank_by"] == "decrease"
    rows.sort(key=lambda r: r["value"], reverse=not decrease)
    # 두 해를 직접 물은 지역별 비교('2020년과 2024년 … 시군별')는 모든 지역
    top = q.get("top") or (len(rows) if q.get("change_from") else 3)
    out = {k: v for k, v in now.items() if k not in ("ranking", "notes")}
    out.update(
        ranking=[{**r, "rank": i} for i, r in enumerate(rows[:top], start=1)],
        total_regions=len(rows),
        rank_by=q["rank_by"],
        change_from=start,
        order="감소 폭이 큰 순" if decrease else "증가 폭이 큰 순",
        # 제목 · 차트에 두 해를 보인다 ('2024년 총인구 변화량'이 아니라 '2020년 → 2024년')
        period_label=f"{start}년 → {year}년" if q.get("change_from") else now.get("period_label"),
        base_indicator=now.get("indicator"),
        indicator=f"{now.get('indicator')} 변화량",
        # 변화량의 단위는 지표의 차이 단위 (비율이면 %p). 두 해의 값은 원래 단위로 보인다
        unit=_change_unit(q, now),
        value_unit=now.get("unit", ""),
        notes=[
            f"{start}년 → {year}년 변화량으로 순위를 매겼습니다",
            *[_left_out_note(name, start, year) for name in left],
            *(now.get("notes") or []),
        ],
        kind="value",
    )
    return out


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
        for r in _leaves(result):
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
        return _combine(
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
        year = indicators.latest_year([] if kind == "rank" else regions, sex)
    if q.get("born") and kind != "trend":
        point = {**q, "year": year, "end_year": None}
        ages = computing.born_ages(point, year)
        q["age_group"] = point.get("age_group")
    if kind == "value" and len(regions) > 1 and q.get("aggregate") == "sum":
        summed = _sum_regions(indicators.compare(ind, regions, year, sex, ages), q)
        return _share_in(summed, q, lambda base: indicators.value(ind, base, year, sex, ages))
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
            return _cohort_trend(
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
        return _group_vs(indicators.compare(ind, regions, year, sex, ages), q)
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
    if (q.get("asked") or {}).get("latest") and kind in LATEST_KINDS and not q.get("year"):
        last = _lookup_span(sp, regions[0] if regions else "전국", sex)[1]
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
        return _combine(parts)
    monthly_sex = sex
    if not any(s.get("by_sex") for s in sp["sources"]):
        sex = "계"
    if lookup.needs_split(sp, sex) and kind != "composition":
        parts = [_compute_lookup(q, sp, kind, regions, year, s, ages) for s in ("남", "여")]
        return _combine(parts)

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
        return _combine(parts, by="region") if len(parts) > 1 else parts[0]
    if kind == "composition":
        return lookup.composition(sp, regions[0], year, sex, ages, q.get("top"))
    if kind == "value" and q.get("aggregate") == "sum" and len(regions) > 1:
        summed = _sum_regions(lookup.compare(sp, regions, year, sex, ages), q)
        return _share_in(summed, q, lambda base: lookup.value(sp, base, year, sex, ages))
    if kind == "value" and q.get("share_of"):
        return _share_of(lookup.value(sp, regions[0], year, sex, ages), sp, year, sex, ages)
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
        return _lookup_trend(q, sp, regions[0], year, sex, ages)
    if kind == "compare":
        return _group_vs(lookup.compare(sp, regions, year, sex, ages), q)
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


MOVE_TABLE = "DT_1B26003_A01"


def _movement_rank(q, kind, sex, ages):
    """전출지(또는 전입지) 하나를 정하고 다른 쪽 시도를 이동자 수로 줄 세운다.
    전출지 · 전입지별 이동자수 표에서 다른 쪽 시도마다 값을 읽는다 (자기 시도 안 이동은 뺀다)"""
    from app.services import dynamic_indicator as di

    origin, destination = q["movement_route"]
    fixed = origin or destination
    if kind != "rank" or sex != "계" or ages or q.get("months") or q.get("months_each"):
        return {
            "status": "band_mismatch",
            "reason": "전출지·전입지별 이동자 수 표에서 요청하신 조건의 순위를 계산할 수 없습니다.",
        }
    year = q.get("year")
    reg = indicators.resolve_region(fixed, year)
    if reg["status"] != "ok":
        return reg
    if reg["kind"] != "시도":
        return {
            "status": "no_region_level",
            "final": True,
            "reason": "전출지·전입지를 나눈 이동자 수는 시도 단위로 제공됩니다.",
        }
    dims, region_dim, _ = di.schema(MOVE_TABLE)
    other = next(d for d in dims if d.no not in (0, region_dim))
    base = {"table": MOVE_TABLE, "item_id": "T70", "level": "시도"}
    when = year or lookup._years(base)[1]
    sp = indicators.spec("이동자 수")
    rows, first = [], None
    for code, name in other.codes.items():
        if code == "00" or code == reg["region_code"]:
            continue
        if origin:
            # 전출지(표의 지역)를 정하고 전입지 칸마다
            src, where = {**base, "filters": {f"c{other.no}_id": code}}, reg["display"]
        else:
            # 전입지 칸을 정하고 전출지(표의 지역)마다
            src, where = {**base, "filters": {f"c{other.no}_id": reg["region_code"]}}, name
        got = lookup.value({**sp, "sources": [src], "monthly_sources": []}, where, when, sex)
        if got.get("status") != "ok" or got.get("value") is None:
            continue
        first = first or got
        rows.append({"region": name, "value": got["value"]})
    if not rows:
        return {"status": "missing_data", "reason": "전출지·전입지별 이동자 수 자료가 없습니다."}
    rows.sort(key=lambda r: -r["value"])
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    top = q.get("top") or len(rows)
    side = "전입지" if origin else "전출지"
    place = reg["display"]
    label = f"{place}에서 옮겨 간 이동자 수" if origin else f"{_ro(place)} 옮겨 온 이동자 수"
    return {
        **{k: first[k] for k in ("source", "basis", "tbl_id", "url") if k in first},
        "status": "ok",
        "indicator": label,
        "year": first.get("year", when),
        "unit": first.get("unit") or "명",
        "level": "시도",
        "order": "높은 순",
        "ranking": rows[:top],
        "total_regions": len(rows),
        "notes": [f"{reg['display']} 안에서 옮긴 사람은 빼고 {side}(시도)마다 센 값입니다"],
        "asked": {**(q.get("asked") or {}), "top": q.get("top")},
    }


def _compute_movement(q, kind, sex, ages):
    if None in q["movement_route"]:
        return _movement_rank(q, kind, sex, ages)
    origin, destination = q["movement_route"]
    reason = q.get("movement_reason")
    if (
        kind not in ("value", "trend", "compare")
        or sex != "계"
        or ages
        or q.get("split_sex")
        or q.get("months")
        or q.get("months_each")
        or q.get("movement_ratio")
        or reason == ""
    ):
        return {
            "status": "band_mismatch",
            "reason": "전출지·전입지별 이동자 수 표에서 요청하신 조건의 값을 계산할 수 없습니다.",
        }
    year = q.get("year") or q.get("end_year")
    routes = q.get("movement_routes") or [q["movement_route"]]
    if len(routes) > 1 and kind != "trend":
        parts = [_route_value(q, route, year, sex, reason) for route in routes]
        return _routes_compared(parts)
    return _route_value(q, [origin, destination], year, sex, reason, kind)


def _routes_compared(parts):
    """경로마다 낸 이동자 수를 지역 비교 꼴로 견준다 ('부산 → 경남'과 '경남 → 부산')"""
    if bad := next((p for p in parts if p.get("status") != "ok"), None):
        return bad
    ordered = sorted(parts, key=lambda p: (p.get("value") is None, -(p.get("value") or 0)))
    valid = [p for p in ordered if p.get("value") is not None]
    first = parts[0]
    keep = ("indicator", "kind", "unit", "formula", "year", "sex", "source", "basis", "tbl_id")
    out = {k: first[k] for k in (*keep, "url") if k in first}
    out.update(
        status="ok",
        values=[{"region": p["region"], "value": p.get("value")} for p in ordered],
        highest=valid[0]["region"] if valid else None,
        lowest=valid[-1]["region"] if valid else None,
        gap=valid[0]["value"] - valid[-1]["value"] if len(valid) >= 2 else None,
        gap_unit=lookup.diff_unit(first),
        notes=list(dict.fromkeys(n for p in parts for n in p.get("notes") or [])),
    )
    return out


def _route_value(q, route, year, sex, reason, kind="value"):
    origin, destination = route
    resolved = [indicators.resolve_region(name, year) for name in (origin, destination)]
    for reg in resolved:
        if reg["status"] != "ok":
            return reg
        if reg["kind"] != "시도":
            return {
                "status": "no_region_level",
                "final": True,
                "reason": "전출지·전입지를 함께 지정하는 이동자 수는 시도 단위로 제공됩니다.",
            }
        if gap := indicators.not_yet_founded(reg, year, "이동자 수"):
            return gap
    start, end = resolved
    src = {
        "table": "DT_1B26B22" if reason else "DT_1B26003_A01",
        "item_id": "T70",
        "level": "시도",
        "filters": {"c2_id": end["region_code"]},
    }
    if reason:
        src["filters"]["c3_id"] = MOVE_REASONS[reason]
    sp = {**indicators.spec("이동자 수"), "sources": [src], "monthly_sources": []}
    when = year or lookup._years(src)[1]
    if kind == "trend":
        result = _lookup_trend(q, sp, start["display"], when, sex, None)
        if result.get("series"):
            _add_yearly_change(result)
            _add_trend_facts(result)
        result["asked"] = q.get("asked") or {}
    else:
        result = lookup.value(sp, start["display"], when, sex)
    if result.get("status") == "ok":
        result["region"] = f"{start['display']} → {end['display']}"
        if reason:
            result["notes"].append(f"전입사유가 '{reason}'인 이동자입니다.")
    else:
        result["final"] = True
    return result


def _lookup_trend(q, sp, region, year, sex, ages):
    asked = q.get("asked") or {}
    lo, hi = _lookup_span(sp, region, sex)
    start, end = timeref.lookup_trend_years(q, lo, hi, year or hi)
    notes = []
    if end < lo:
        return {
            "status": "out_of_range",
            "indicator": sp["name"],
            "reason": f"{sp['name']} 자료는 {lo}~{hi}년만 있습니다.",
            "available_years": [lo, hi],
            "asked_year": q.get("start_year") or end,
        }
    if start < lo:
        notes.append(f"{sp['name']} 자료가 {lo}년부터 있어 {lo}년부터 봤습니다")
        start = lo
    said_end = q.get("end_year") or q.get("year")
    past_end = bool(said_end and said_end > hi and not asked.get("recent"))
    # 물은 기간이 자료 끝 해 뒤로 넘는다: 남은 해를 올해 월별 값 · 장래추계로 채우거나 잘라 내고
    # 밝힌다 (_period_tail). 출생 연도 묶음 · 여러 해 합계는 전처럼 자료 끝 해까지만 본다
    tail = past_end and not q.get("born") and q.get("aggregate") != "sum"
    if q.get("born"):
        result = _cohort_trend(
            q, sp["name"], start, end, lambda y, a: lookup.value(sp, region, y, sex, a)
        )
    else:
        result = lookup.trend(sp, region, start, end, sex, ages)
    if result.get("status") == "ok":
        tail = tail and bool(result.get("series"))
        if past_end and not tail:
            notes.append(f"{sp['name']} 자료가 {hi}년까지 있어 {hi}년까지 봤습니다")
        result["notes"] = result["notes"] + notes
        if q.get("aggregate") == "sum" and result.get("kind") == "count":
            return _sum_years(result)
        if tail:
            _period_tail(result, sp, region, start, said_end, sex, ages)
    return result


def _years_text(years):
    """[2026, 2027] → '2026~2027년', [2024, 2026] → '2024 · 2026년'"""
    years = sorted(years)
    if len(years) == 1:
        return f"{years[0]}년"
    if years == list(range(years[0], years[-1] + 1)):
        return f"{years[0]}~{years[-1]}년"
    return " · ".join(str(y) for y in years) + "년"


def _period_tail(result, sp, region, start, said_end, sex, ages):
    """물은 기간의 끝(said_end)이 연간 자료 끝 해보다 뒤인 추이 (11/30). 남은 해를 셋으로 나눈다
      올해 전의 해 → 다른 통계표에 있을 수 있다: 잘라 낸 대안으로 답하되 통계표를 먼저 찾는다
      올해        → 건수 지표면 월별 자료의 1월~최신 달 합을 따로 한 줄로 (전년 같은 기간과 견줌)
      올해 뒤     → 실적은 어디에도 없다. 장래추계 출처가 있으면 추계값을 실적이 아니라고 밝혀
                    따로 적고, 없으면 표를 찾지 않고 바로 잘라 낸 대안으로 답한다
    전체 변화 · 전년 대비는 연간 실적만으로 계산한다 (올해 몇 달 합 · 추계와 섞지 않는다)"""
    name = sp["name"]
    hi = result["series"][-1]["year"]
    this = date.today().year
    leads, missing = [], list(range(hi + 1, min(said_end, this - 1) + 1))
    covered = hi
    if hi < this <= said_end:
        ytd = lookup.year_to_date(sp, region, this, sex, ages)
        if ytd is None:
            missing.append(this)
        else:
            result["this_year"] = ytd
            covered = this
            m = ytd["months"][1]
            leads.append(f"{this}년은 {m}월까지의 월별 값")
            result["notes"].append(
                f"{this}년은 연간 자료가 아직 없어 월별 자료의 최신 달({m}월)까지 합한 값입니다"
                + (f" ({this - 1}년 같은 기간과 견줌)" if "diff" in ytd else "")
            )
            _add_extra_source(result, ytd)
    future = list(range(max(hi, this) + 1, said_end + 1))
    proj = None
    if future and sex in (None, "계") and not ages:
        proj = lookup.projection_values(sp, region, hi, said_end)
    shown = {y: v for y, v in ((proj or {}).get("values") or {}).items() if y in future}
    missing += [y for y in future if y not in shown]
    if shown:
        years = sorted(shown)
        covered = max(covered, years[-1])
        result["projection"] = {
            "series": [{"year": y, "value": shown[y]} for y in years],
            "scenario": proj["scenario"],
            "basis": proj.get("basis"),
        }
        leads.append(f"{_years_text(years)}은 아직 실적이 없어 장래인구추계({proj['scenario']}) 값")
        note = (
            f"{_years_text(years)} 값은 {proj.get('basis') or '장래인구추계'}의 "
            f"{proj['scenario']} 값으로 실적이 아닙니다. 다음 추계 때 바뀔 수 있습니다"
        )
        if proj.get("rounded"):
            note += f". 추계표는 {proj['rounded']} 단위로 공표됩니다"
        same = (proj.get("values") or {}).get(hi)
        actual = result["series"][-1]["value"]
        if same is not None and actual is not None and same != actual:
            unit = result.get("unit", "")
            note += (
                f". 같은 추계의 {hi}년 값은 {same:,}{unit}으로 실적({actual:,}{unit})과 달라 "
                "실적과 추계를 바로 이어 견주기 어렵습니다"
            )
        result["notes"].append(note)
        _add_extra_source(result, proj)
    lead = ""
    if missing:
        why = "아직 오지 않은 해라 " if min(missing) > this else "아직 "
        lead = (
            f"{_years_text(missing)} {josa(name, '은는')} {why}자료가 없어 "
            f"{start}~{covered}년으로 답합니다."
        )
        result["changed_condition"] = {
            "name": "연도",
            "from": f"{start}~{said_end}년",
            "to": f"{start}~{covered}년",
            "others": [],
            "applied": {"end_year": covered},
            "because": "out_of_range",
        }
        if min(missing) <= this:
            # 지난해 · 올해 값은 다른 통계표에 있을 수 있다: 대안을 내기 전에 표를 먼저 찾는다
            # (ask_session._table_for_asked_year). 미래 해는 어느 표에도 실적이 없어 빼고 찾는다
            result["changed_condition"]["tables_first"] = True
            result["changed_condition"]["asked"] = {"end_year": min(said_end, this)}
    else:
        result["notes"].append(f"{name} 연간 자료는 {hi}년까지 있습니다")
    if leads:
        lead = f"{lead} {', '.join(leads)}으로 따로 적었습니다.".strip()
    if lead:
        result["lead"] = f"{lead} {result['lead']}" if result.get("lead") else lead
    monthly = "있음" if "this_year" in result else "없음"
    flow.add(
        "기간 끝",
        "대안" if missing else "채움",
        f"물은 끝 {said_end}년 · 연간 자료 끝 {hi}년 · 올해 월별 {monthly}"
        f" · 추계 {_years_text(sorted(shown)) if shown else '없음'}"
        + (f" · 없음 {_years_text(missing)}" if missing else ""),
    )


def _add_extra_source(result, src):
    if not src.get("tbl_id") or src["tbl_id"] == result.get("tbl_id"):
        return
    extra = result.setdefault("extra_sources", [])
    if all(e.get("tbl_id") != src["tbl_id"] for e in extra):
        extra.append({k: src.get(k) for k in ("source", "basis", "tbl_id", "url")})


def _cohort_trend(q, indicator, start, end, value):
    rows, notes, template = [], [], None
    for year in range(start, end + 1):
        bands = slots.birth_ages([tuple(b) for b in q["born"]["spans"]], year)
        if not bands:
            continue
        point = value(year, bands)
        if point.get("status") != "ok":
            return point
        template = point
        rows.append({"year": year, "value": point.get("value")})
        notes.extend(point.get("notes") or [])
    valid = [r for r in rows if r["value"] is not None]
    if not valid or template is None:
        return {"status": "missing_data", "reason": "해당 출생 집단의 기간 자료가 없습니다."}
    first, last = valid[0], valid[-1]
    out = {k: v for k, v in template.items() if k not in ("value", "year")}
    out.update(
        indicator=f"{q['born']['expr']} {indicator}", series=rows, notes=list(dict.fromkeys(notes))
    )
    out["formula"] = "각 조회 연도에서 출생연도를 뺀 만 나이의 자료"
    change = {
        "from_year": first["year"],
        "to_year": last["year"],
        "diff": round(last["value"] - first["value"], 3),
        "diff_unit": "%p" if out.get("kind") == "ratio" else out.get("unit", ""),
    }
    if out.get("kind") == "count" and first["value"]:
        change.update(rate=round((last["value"] / first["value"] - 1) * 100, 2), rate_unit="%")
    out["change"] = change
    return out


def _lookup_span(sp, region, sex):
    reg = indicators.resolve_region(region)
    level = lookup.REGION_LEVEL.get(reg.get("kind"), "시군구") if reg["status"] == "ok" else "시도"
    spans = []
    for s in sp["sources"]:
        if s.get("national_only") and level != "전국":
            continue
        if lookup.LEVELS[s["level"]] < lookup.LEVELS[level]:
            continue
        eff = lookup._effective(s, sex if sex != "계" or not s.get("by_sex") else "남")
        if eff and None not in (span := lookup._years(eff)):
            spans.append(span)
    if not spans:
        return 0, 9999
    return min(a for a, _ in spans), max(b for _, b in spans)


def _combine(parts, by=None):
    for p in parts:
        if p.get("status") != "ok":
            return p
    out = {
        **{k: parts[0][k] for k in ("source", "basis", "tbl_id", "url") if k in parts[0]},
        "status": "ok",
        "split": parts,
    }
    if by:
        out["split_by"] = by
    return out


def _age_bands(q, regions, year, sexes):
    """연령대별 인구 (남 · 여면 인구 피라미드). 지역 하나 · 한 해씩만 보인다"""
    result = _combine(indicators.age_bands(regions[0], year, sexes, q.get("age_step") or 5))
    if result.get("status") != "ok":
        return result
    first = result["split"][0]
    start, end = q.get("start_year"), q.get("end_year")
    years = len(q.get("years_said") or []) > 1 or (start and end and start != end)
    if len(regions) > 1 or years:
        name = "연령대별 인구" if len(sexes) == 1 else "인구 피라미드"
        first["one_at_a_time"] = f"{first['region']} {first['year']}년"
        first.setdefault("notes", []).append(
            f"{josa(name, '은는')} 지역 하나 · 한 해씩 보입니다 ({first['one_at_a_time']}). "
            "다른 지역이나 연도는 따로 물어봐 주세요"
        )
    return first if len(sexes) == 1 else result


SEX_LABEL = {"남": "남자", "여": "여자"}


def _larger_label(row, by_sex):
    return SEX_LABEL.get(row.get("sex"), "") if by_sex else str(row.get("indicator") or "")


def _with_larger(result, q):
    """'어느 쪽이 더 많아'를 물었으면 두 값 가운데 큰 쪽 · 차이 · 몇 배를 첫 줄(lead)로 둔다.
    지표 둘(출생아 · 사망자)이나 남녀 둘의 한 시점 값이고 단위 · 연도 · 지역이 같을 때만"""
    if not (q.get("asked") or {}).get("which_larger") or result.get("status") != "ok":
        return result
    parts = result.get("split") or []
    rows = [_leaves(p) for p in parts]
    if len(parts) != 2 or any(len(r) != 1 for r in rows):
        return result
    a, b = rows[0][0], rows[1][0]
    same = ("unit", "year", "region", "as_of")
    if a.get("value") is None or b.get("value") is None or any(a.get(k) != b.get(k) for k in same):
        return result
    by_sex = result.get("split_by") != "indicator"
    if not (_larger_label(a, by_sex) and _larger_label(b, by_sex)):
        return result
    big, small = (a, b) if a["value"] >= b["value"] else (b, a)
    hi, lo = _larger_label(big, by_sex), _larger_label(small, by_sex)
    gap = big["value"] - small["value"]
    gap = round(gap, 2) if isinstance(gap, float) else gap
    head = f"{_josa(str(a.get('indicator') or ''), '은는')} " if by_sex else ""
    if gap == 0:
        line = f"{head}{josa(hi, '과와')} {josa(lo, '이가')} 같습니다."
    else:
        times = f" ({round(big['value'] / small['value'], 2)}배)" if small["value"] else ""
        diff = wording._num(gap, wording._tail(big.get("unit") or ""))
        line = f"{head}{josa(hi, '이가')} {lo}보다 {diff} 많습니다{times}."
    result["lead"] = line
    # line: 답 판정 요약의 '큰 쪽 판정' 줄 (없으면 판정이 비교가 빠졌다고 본다)
    result["verdict"] = {"larger": hi, "smaller": lo, "gap": gap, "line": line}
    return result


def _common_year(parts):
    leaves = [r for p in parts for r in _leaves(p)]
    if len({(r.get("year"), r.get("as_of")) for r in leaves}) <= 1:
        return None
    years = [r["year"] for r in leaves if r.get("year")]
    if any(r.get("as_of") for r in leaves):
        years.append(indicators._data_years()[1])
    return min(years) if years else None


def _sum_indicators(parts, q):
    leaves = [_leaves(p) for p in parts]
    if any(len(ls) != 1 for ls in leaves):
        return None
    rows = [ls[0] for ls in leaves]
    if len({(r.get("year"), r.get("as_of")) for r in rows}) > 1:
        return None
    if len({r.get("unit") for r in rows}) > 1 or any(r.get("value") is None for r in rows):
        return None
    if any(r.get("kind", "count") != "count" and r.get("unit") not in ("명", "건") for r in rows):
        return None
    names = [r.get("indicator") for r in rows]
    notes = list(dict.fromkeys(n for r in rows for n in r.get("notes", [])))
    return {
        **{
            k: rows[0][k]
            for k in ("source", "basis", "tbl_id", "url", "unit", "region", "year")
            if k in rows[0]
        },
        "status": "ok",
        "kind": "count",
        "indicator": " + ".join(names),
        "value": sum(r["value"] for r in rows),
        "members": [{"region": r.get("indicator"), "value": r["value"]} for r in rows],
        "extra_sources": [
            {k: r.get(k) for k in ("source", "basis", "tbl_id", "url")}
            for r in rows[1:]
            if r.get("tbl_id") != rows[0].get("tbl_id")
        ],
        "notes": notes,
    }


def _pair_question(base, pair, asked):
    """묶음 하나의 값 질문: 그 지역 · 그해 (달이 있으면 그달)"""
    q = {**base, "regions": [pair[0]], "year": pair[1], "asked": asked}
    if len(pair) > 2:
        q.update(months_each=[list(pair[2])], months=None)
    return q


def _pairs_answered(pairs, parts):
    """묶음마다 낸 값을 나란히. 못 낸 묶음은 빼고 이유를 밝힌다 (하나가 실패했다고 답 전체를
    그 실패로 바꾸지 않는다). 모두 못 내면 첫 실패"""
    ok = [p for p in parts if p.get("status") == "ok"]
    if not ok or len(ok) == len(parts):
        return _combine(parts, "pair")
    failed = [
        (f"{pair[1]}년 {pair[0]}", p)
        for pair, p in zip(pairs, parts, strict=True)
        if p.get("status") != "ok"
    ]
    why = failed[0][1].get("reason") or ""
    said = josa(", ".join(label for label, _ in failed), "은는")
    note = f"{said} 값을 낼 수 없어 뺐습니다" + (f" ({why.rstrip('.')})" if why else "")
    _leaves(ok[0])[0].setdefault("notes", []).append(note)
    return ok[0] if len(ok) == 1 else _combine(ok, "pair")


def _sum_pairs(pairs, rows, indicator):
    """요청한 모든 묶음에 같은 단위의 건수 값이 있을 때만 더한다."""
    missing = [
        pair
        for pair, r in zip(pairs, rows, strict=True)
        if r.get("status") != "ok" or r.get("value") is None or r.get("changed_condition")
    ]
    if missing:
        labels = ", ".join(
            f"{year}년"
            + (f" {computing._month_label(*period[0])}" if period else "")
            + f" {region}"
            for region, year, *period in missing
        )
        return {
            "status": "missing_data",
            "indicator": indicator,
            "reason": f"{labels} 자료가 없어 요청한 합계를 계산할 수 없습니다.",
        }
    if len({r.get("unit") for r in rows}) > 1 or any(
        r.get("split") or (r.get("kind", "count") != "count" and r.get("unit") not in ("명", "건"))
        for r in rows
    ):
        return {
            "status": "partial_match",
            "indicator": indicator,
            "reason": "같은 단위의 건수로 확인할 수 없어 요청한 합계를 계산할 수 없습니다.",
        }
    labels = [f"{wording._when(r)} {r.get('region') or ''}".strip() for r in rows]
    first = rows[0]
    return {
        **{k: first[k] for k in ("source", "basis", "tbl_id", "url", "unit", "sex") if k in first},
        "status": "ok",
        "kind": "count",
        "indicator": first.get("indicator"),
        "region": "합계",
        "pairs": pairs,
        "period_label": "와 ".join(labels) if len(labels) == 2 else ", ".join(labels),
        "value": sum(r["value"] for r in rows),
        "members": [
            {"region": label, "value": r["value"]} for label, r in zip(labels, rows, strict=True)
        ],
        "notes": list(dict.fromkeys(n for r in rows for n in r.get("notes", []))),
    }


def _leaves(result):
    if not result.get("split"):
        return [result]
    return [leaf for p in result["split"] for leaf in _leaves(p)]


def label_area(value, area):
    """표가 한 권역만 담으면 합계 행은 전국이 아니다: 결과에 적힌 '전국'을 그 권역 이름으로"""
    if isinstance(value, list):
        for v in value:
            label_area(v, area)
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in ("region", "base") and v == "전국":
                value[k] = area
            else:
                label_area(v, area)


def _sum_regions(result, q):
    if result.get("status") != "ok":
        return result
    if result.get("kind", "count") != "count" and result.get("unit") not in ("명", "건"):
        return result
    values = result["values"]
    if any(v["value"] is None for v in values):
        missing = ", ".join(v["region"] for v in values if v["value"] is None)
        return {**result, "status": "missing_data", "reason": f"{missing} 자료가 없습니다."}
    name = q.get("group") or " + ".join(v["region"] for v in values)
    drop = ("values", "highest", "lowest", "gap", "gap_unit")
    out = {k: v for k, v in result.items() if k not in drop}
    out.update(
        region=name,
        value=sum(v["value"] for v in values),
        members=values,
    )
    if q.get("group"):
        members = ", ".join(v["region"] for v in values)
        out["notes"] = [f"{name}: {members}의 합계"] + out.get("notes", [])
    return out


def _group_vs(result, q):
    """묶음 합계 vs 따로 든 지역 비교 (_group_against_others 의 group_split).
    묶음 지역 값을 합계 하나로 세워 비교 목록 · 가장 큰 곳 · 차이 · 몇 배를 다시 낸다.
    수(명 · 건)가 아니면 더할 수 없어 그대로"""
    split = q.get("group_split")
    if not split or result.get("status") != "ok":
        return result
    if result.get("kind", "count") != "count" and result.get("unit") not in ("명", "건"):
        return result
    names = {indicators.resolve_region(m).get("display") for m in split["members"]}
    inside = [v for v in result["values"] if v["region"] in names]
    outside = [v for v in result["values"] if v["region"] not in names]
    if len(inside) != len(names) or not outside or any(v["value"] is None for v in inside):
        return result
    label = split["label"]
    values = [{"region": label, "value": sum(v["value"] for v in inside)}, *outside]
    values.sort(key=lambda x: (x["value"] is None, -(x["value"] or 0)))
    valid = [v for v in values if v["value"] is not None]
    out = {k: v for k, v in result.items() if k != "ratio"}
    out.update(
        values=values,
        highest=valid[0]["region"],
        lowest=valid[-1]["region"],
        gap=valid[0]["value"] - valid[-1]["value"] if len(valid) >= 2 else None,
        group_members=inside,  # 'members' 는 합계 값 하나짜리 답(_sum_regions)의 표시라 쓰지 않는다
    )
    if len(valid) == 2 and valid[-1]["value"]:
        times = round(analysis.times(valid[0]["value"], valid[-1]["value"]), 2)
        out["ratio"] = {"a": valid[0]["region"], "b": valid[-1]["region"], "value": times}
    member_names = ", ".join(v["region"] for v in inside)
    out["notes"] = [f"{label}: {member_names}의 합계"] + (result.get("notes") or [])
    return out


def _share_in(result, q, value_of):
    """'서울 인구 중 강남3구 비율'(share_base): 묶음 합계를 그 시도 값으로 나눈 비율.
    _share_of 와 같은 모양"""
    base = q.get("share_base")
    if not base or result.get("status") != "ok" or result.get("value") is None:
        return result
    total = value_of(base)
    if total.get("status") == "ok" and total.get("value"):
        result["share"] = {
            "base": total.get("region") or base,
            "base_value": total["value"],
            "value": round(analysis.share(result["value"], total["value"]), 2),
        }
    return result


def _sum_region_periods(parts, q):
    for p in parts:
        if p.get("status") != "ok":
            return p
    summed = all("members" in p and "value" in p for p in parts)
    if not summed or len({p.get("year") for p in parts}) > 1:
        return _combine(parts, by="region")
    values = [{"region": p.get("region"), "value": p["value"]} for p in parts]
    return _sum_regions({**parts[0], "values": values}, q)


def _sum_years(result):
    series = result["series"]
    out = {k: v for k, v in result.items() if k not in ("series", "change")}
    out.update(
        year=f"{series[0]['year']}~{series[-1]['year']}",
        value=sum(s["value"] for s in series),
        members=[{"region": f"{s['year']}년", "value": s["value"]} for s in series],
    )
    out["notes"] = [f"{series[0]['year']}~{series[-1]['year']}년({len(series)}개년) 합계"] + out[
        "notes"
    ]
    return out


def _share_of(result, sp, year, sex, ages):
    if result.get("status") != "ok" or result.get("value") is None:
        return result
    total = lookup.value(sp, "전국", year, sex, ages)
    if total.get("status") == "ok" and total.get("value"):
        result["share"] = {
            "base": "전국",
            "base_value": total["value"],
            "value": round(analysis.share(result["value"], total["value"]), 2),
        }
    return result


def _add_yearly_change(result):
    kind = result.get("kind") or indicators.INDICATORS[result["indicator"]]["kind"]
    for prev, cur in zip(result["series"], result["series"][1:], strict=False):
        if prev["value"] is None or cur["value"] is None:
            continue
        diff = analysis.change(prev["value"], cur["value"])
        cur["diff_from_prev"] = int(diff) if kind == "count" else round(diff, 3)
        if kind == "count" and prev["value"]:
            cur["rate_from_prev"] = round(analysis.growth_rate(prev["value"], cur["value"]), 2)


def _add_trend_facts(result):
    series = [s for s in result["series"] if s["value"] is not None]
    if len(series) < 2:
        return
    c = result["change"]
    years = series[-1]["year"] - series[0]["year"]
    if years:
        c["per_year"] = round(c["diff"] / years, 3)
    first, last = series[0]["value"], series[-1]["value"]
    if "cagr" in c:
        pass
    elif years and "rate" in c and c.get("diff_unit") != "%p" and first > 0 and last > 0:
        c["cagr"] = round(((last / first) ** (1 / years) - 1) * 100, 1)
    ordered = sorted(series, key=lambda s: s["value"])
    result["lowest_years"] = [{"year": s["year"], "value": s["value"]} for s in ordered[:5]]
    result["highest_years"] = [{"year": s["year"], "value": s["value"]} for s in ordered[::-1][:5]]
    result["runs"] = {}
    for name, test in (("positive", lambda x: x > 0), ("negative", lambda x: x < 0)):
        end = next((i for i in range(len(series) - 1, -1, -1) if test(series[i]["value"])), None)
        if end is None:
            continue
        start = end
        while start > 0 and test(series[start - 1]["value"]):
            start -= 1
        result["runs"][name] = {
            "since": series[start]["year"],
            "until": series[end]["year"],
            "years": end - start + 1,
        }
    v = [s["value"] for s in series]
    turns = [series[i]["year"] for i in range(2, len(v)) if v[i] > v[i - 1] <= v[i - 2]]
    if turns:
        result["rebound_year"] = turns[-1]
