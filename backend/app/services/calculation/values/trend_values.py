"""통계 추이, 기간별 변화와 자료 시점을 계산한다."""

from datetime import date

from app.services.calculation import analysis, computing, indicator_values
from app.services.calculation.values import combined_values
from app.services.language import timeref
from app.services.language.josa import josa
from app.services.observability import flow
from app.services.retrieval import slots
from app.services.statistics import indicators, lookup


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
            "value": indicator_values._difference(r["value"], prev[r["region"]]),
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
        unit=indicator_values._change_unit(q, now),
        value_unit=now.get("unit", ""),
        notes=[
            f"{start}년 → {year}년 변화량으로 순위를 매겼습니다",
            *[indicator_values._left_out_note(name, start, year) for name in left],
            *(now.get("notes") or []),
        ],
        kind="value",
    )
    return out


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
    grouped = isinstance(region, indicators.RegionSet)  # 묶음은 연간 자료 끝 해까지만 더한다
    tail = past_end and not q.get("born") and q.get("aggregate") != "sum" and not grouped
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
            return combined_values._sum_years(result)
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
    reg = indicators.resolve_region(indicators.member_names(region)[0])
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
