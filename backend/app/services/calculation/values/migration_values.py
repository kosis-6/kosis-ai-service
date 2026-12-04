"""전출지·전입지별 이동 통계를 조회하고 비교한다."""

from app.services.calculation.values import trend_values
from app.services.qa.patterns import MOVE_REASONS, _ro
from app.services.statistics import indicators, lookup

MOVE_TABLE = "DT_1B26003_A01"


def _movement_rank(q, kind, sex, ages):
    """전출지(또는 전입지) 하나를 정하고 다른 쪽 시도를 이동자 수로 줄 세운다.
    전출지 · 전입지별 이동자수 표에서 다른 쪽 시도마다 값을 읽는다 (자기 시도 안 이동은 뺀다)"""
    from app.services.table_binding import dynamic_indicator as di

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
        result = trend_values._lookup_trend(q, sp, start["display"], when, sex, None)
        if result.get("series"):
            trend_values._add_yearly_change(result)
            trend_values._add_trend_facts(result)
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
