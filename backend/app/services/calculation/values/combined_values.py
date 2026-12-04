"""여러 통계값을 비교하거나 합산한다."""

from app.services.calculation import computing
from app.services.language.josa import josa
from app.services.presentation import wording
from app.services.qa.patterns import _josa
from app.services.statistics import indicators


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


def _sum_indicators(parts):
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
    # 단위가 '명'이어도 평균(세대당 인구)은 더하지 않는다
    if result.get("kind", "count") != "count":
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


def compute_existing_regions(rs, year, calc):
    """여러 지역 한 해 값 · 비교: 그 해에 아직 없던 지역(1990년 세종)이 있으면 있는 지역만
    답하고, 없던 지역은 생긴 해를 밝히며 그 해부터 함께 볼 수 있다고 안내한다"""
    whole = calc(rs)
    if whole.get("status") != "region_not_in_year" or len(rs) < 2:
        return whole
    parts = {r: calc([r], how="value") for r in rs}
    gone = {r: p for r, p in parts.items() if p.get("status") == "region_not_in_year"}
    rest = [r for r in rs if r not in gone]
    if not gone or not rest:
        return whole
    again = calc(rest) if len(rest) > 1 else parts[rest[0]]
    if again.get("status") != "ok":
        if len(rest) > 1 or again.get("status") != "out_of_range":
            return whole
        # 남은 지역도 그해 자료가 없다 ('1990년 세종 · 대전': 총인구는 2008년부터). 남은 지역의
        # 결과로 넘겨 연도 대안이 남은 지역 하나의 값으로 바꿔 답하게 한다 (_substituted 가
        # rest_regions 를 본다). 세종은 자료가 없다고 밝힌다 (11/30 세진)
        again["rest_regions"] = rest
    notes = []
    for r, p in gone.items():
        where = p.get("region") or r
        born = p.get("available_from") or indicators.FOUNDED.get(where)
        notes.append(
            f"{josa(where, '은는')} {born}년에 생겨 {year}년 값이 없습니다"
            if born
            else f"{josa(where, '은는')} {year}년 값이 없습니다"
        )
    if borns := [
        b
        for p in gone.values()
        if (b := p.get("available_from") or indicators.FOUNDED.get(p.get("region")))
    ]:
        notes.append(f"{max(borns)}년부터는 {len(rs)}곳을 함께 비교할 수 있습니다")
    again["notes"] = [*notes, *(again.get("notes") or [])]
    again["absent_regions"] = [
        {
            "region": p.get("region") or r,
            "born": p.get("available_from") or indicators.FOUNDED.get(p.get("region")),
        }
        for r, p in gone.items()
    ]
    return again


def compute_region_trend(r, q, year, calc):
    """지역마다 추이: 시작 해에 아직 없던 지역(세종 등)은 생긴 해부터 보고 그렇게 밝힌다.
    한 지역 때문에 다른 지역의 답까지 거절하지 않는다"""
    part = calc([r])
    born = part.get("available_from") or indicators.FOUNDED.get(part.get("region"))
    end = q.get("end_year") or year
    if part.get("status") != "region_not_in_year" or not born or born > end:
        return part
    again = calc([r], {**q, "start_year": born})
    if again.get("status") == "ok":
        where = part.get("region") or r
        note = f"{josa(where, '은는')} {born}년에 생겨 {born}년부터 봤습니다"
        again["notes"] = [note, *(again.get("notes") or [])]
    return again
