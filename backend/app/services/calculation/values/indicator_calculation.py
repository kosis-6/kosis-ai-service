"""해석된 조건에 맞는 지표의 조회와 계산을 실행한다."""

from app.core.stats_db import StatsTableMissing
from app.services.calculation import computing, cross_indicator, indicator_values, region_share
from app.services.calculation.values import combined_values, monthly_values
from app.services.language.josa import josa, ro
from app.services.presentation import wording
from app.services.qa import correction, parsing
from app.services.qa.patterns import (
    AGE_SEX,
    BIRTH_PAIR_NOTE,
    BIRTH_RATIO_OPPOSITE,
    CROSS_DYNAMIC,
    PEOPLE_INDICATOR,
    _josa,
)
from app.services.review import substitute
from app.services.statistics import indicators, lookup


def calculate_indicator(q):
    lookup.refresh_if_reloaded()
    kind = q.get("type")
    ind = q.get("indicator") or ""
    regions = q.get("regions") or []
    sex = q.get("sex") or "계"
    ages = [tuple(a) for a in q.get("ages") or []] or None
    lo, hi = indicators._data_years()
    year = q.get("year") or hi
    if q.get("born"):
        ages = computing.born_ages(q, hi)
        if not ages and kind != "trend":
            return {
                "status": "missing_data",
                "reason": "조회 연도에는 해당 출생 집단이 아직 태어나지 않았습니다.",
            }

    if kind == "parse_error":
        return {
            "status": "parse_error",
            "reason": "질문을 이해하지 못했습니다. 지역·연도·지표를 넣어 다시 질문해 주세요.",
        }
    if kind == "other":
        return {
            "status": "not_supported_question",
            "reason": "지역별 인구통계 질문에만 답할 수 있습니다.",
            "supported": list(indicators.specs()),
        }
    if q.get("dated_months"):
        m0, m1 = q["months"]
        if (q["start_year"], m0) > (q["end_year"], m1):
            return {
                "status": "out_of_range",
                "reason": "시작 연월이 종료 연월보다 뒤입니다. 기간을 확인해 주세요.",
                "final": True,
            }
    if q.get("movement_route") and ind == "이동자 수":
        try:
            return indicator_values._compute_movement(q, kind, sex, ages)
        except StatsTableMissing:
            raise
        except Exception as e:
            return computing._calc_error(e)

    if (housing := q.get("housing_condition")) and not indicator_values._dynamic_fits(q):
        return {
            "status": "unknown_indicator",
            "indicator": f"{housing} 거주 인구",
            "reason": f"'{housing}' 조건의 인원 수를 확인할 수 없습니다.",
        }

    names = q.get("indicators") or []
    if len(names) > 1 and kind in ("value", "trend", "compare", "rank"):
        measures = q.get("measure_conditions") or {}

        def each(extra=None):
            return [
                computing.compute(
                    {
                        **measures.get(n, {**q, "indicators": None, "indicator": n, "term": n}),
                        **(extra or {}),
                    }
                )
                for n in names
            ]

        parts = each()
        ok = [p for p in parts if p.get("status") == "ok"]
        if not ok:
            return parts[0]
        if (
            not measures
            and kind == "value"
            and not q.get("year")
            and (year := indicator_values._common_year(ok))
        ):
            asked = {**(q.get("asked") or {}), "latest": False}
            parts = each({"year": year, "asked": asked})
            ok = [p for p in parts if p.get("status") == "ok"]
            if not ok:
                return parts[0]
        whole = len(ok) == len(parts)
        if q.get("aggregate") == "sum" and kind == "value" and whole:
            if total := indicator_values._sum_indicators(ok):
                return total
        result = indicator_values._with_larger(indicator_values._combine(ok, by="indicator"), q)
        if (q.get("asked") or {}).get("birth_pair"):
            ok[0].setdefault("notes", []).insert(0, BIRTH_PAIR_NOTE)
        missed = [n for n, p in zip(names, parts, strict=False) if p.get("status") != "ok"]
        if missed:
            ok[0].setdefault("notes", []).append(
                josa(", ".join(missed), "은는") + " 이 조건으로 답할 수 없어 뺐습니다"
            )
        return result

    refusal = (
        "causal_question"
        if kind == "causal"
        else "prediction_question"
        if q.get("prediction")
        else None
    )
    if refusal:
        if not (q.get("dynamic_spec") or indicators.spec(ind)) or q.get("unsupported"):
            return indicator_values._limit_result(refusal, None)
        # 예측은 그 지역(말하지 않았으면 전국)의 지금까지 변화를 대신 보인다. 원인 질문은 지역이
        # 없으면 지역별 값을 견준다. 미래 연도는 자료가 없으니 자료 마지막 해로 둔다
        if refusal == "prediction_question" and not regions:
            regions = ["전국"]
        kind = "trend" if regions else "rank"
        q = {**q, "prediction": False, "start_year": None, "end_year": None, "regions": regions}
        future = (q.get("year") or 0) > indicators._data_years()[1]
        q["year"] = None if kind == "trend" or future else q.get("year")

    if area := q.get("sub_area"):
        out = {
            "status": "unknown_region",
            "region": area[0],
            "reason": f"'{area[0]}'처럼 동·생활권 단위 자료는 없습니다.",
            "alternative": area[1],
        }
        if len(area) > 2 and area[2]:
            out["also"] = substitute.also_text(area[0], area[2])
        return out
    if bad := q.get("ungrounded_region"):
        return {
            "status": "unknown_region",
            "region": bad,
            "reason": "질문의 지역을 시도·시군구로 확인하지 못했습니다.",
        }
    if kind == "rank" and q.get("rank_by") in ("decrease", "increase"):
        return indicator_values._rank_by_change(q, hi)
    if kind == "rank" and q.get("region_mean"):
        return correction._mean_of_regions(q)
    if q.get("region_share") and not q.get("unsupported_condition"):
        if (shared := region_share.compute(q, computing.compute)) is not None:
            return shared
    if q.get("cross"):
        if cond := q.get("unsupported_condition"):
            return computing._unsplit(ind, cond)
        if q["cross"].get("dynamic"):
            return {
                "status": CROSS_DYNAMIC,
                "indicator": ind,
                "reason": f"{josa(ind, '은는')} 지표 사전에 없는 값이 섞여 있어 "
                "통계표에서 찾아 계산해야 합니다.",
            }
        result = cross_indicator.compute(q, computing.compute)
        for r in indicator_values._leaves(result):
            if r.get("series"):
                indicator_values._add_yearly_change(r)
                indicator_values._add_trend_facts(r)
            r["asked"] = {**(q.get("asked") or {}), "top": q.get("top")}
        return result
    dyn = q.get("dynamic_spec") if indicator_values._dynamic_fits(q) else None
    sp = dyn or (None if q.get("unsupported") else indicators.spec(ind))
    base = q.get("birth_ratio_base")
    if sp and sp["name"] in BIRTH_RATIO_OPPOSITE and base is not None and base != 100:
        if base < 1:
            return {
                "status": "band_mismatch",
                "indicator": sp["name"],
                "reason": "기준 인원은 1명 이상이어야 합니다.",
                "final": True,
            }
        sp = {
            **sp,
            "name": parsing.birth_ratio_label(sp["name"], base),
            "unit": "명",
            "formula": f"{sp['formula'].removesuffix(' × 100')} × {base:,}",
            "sources": [{**source, "den_scale": base} for source in sp["sources"]],
        }
    if q.get("dated_months") and (
        not sp or not sp.get("monthly_sources") or lookup.kind_of(sp) != "count"
    ):
        return {
            "status": "band_mismatch",
            "indicator": ind,
            "reason": "요청한 연월 범위를 합산할 수 있는 월별 건수 자료가 없습니다.",
        }
    if sp and sp.get("monthly_sources") and lookup.MONTHS.get() is not None:
        monthly_sources = sp["monthly_sources"]
        if sex in ("남", "여"):
            monthly_sources = [s for s in monthly_sources if sex in (s.get("by_sex") or {})] or (
                monthly_sources
            )
        sp = {**sp, "sources": monthly_sources}
    if dyn and (dyn.get("ages_in_filters") or dyn.get("ignore_ages")):
        ages = None
    population = sp["name"] == "총인구" if sp else not ind or bool(PEOPLE_INDICATOR.search(ind))
    if kind == "composition" and population and not q.get("unsupported"):
        if not regions:
            return {"status": "missing_region", "reason": "어느 지역인지 질문에 없습니다."}
        by = "sex" if q.get("by") == "sex" else "age"
        try:
            if (q.get("asked") or {}).get("latest"):
                year = indicators.latest_year(regions[:1])
            if q.get("by") == AGE_SEX:
                return indicator_values._age_bands(q, regions, year, ("남", "여"))
            if by == "age" and q.get("age_step"):
                return indicator_values._age_bands(q, regions, year, (sex,))
            return indicators.composition(regions[0], year, by, sex)
        except StatsTableMissing as e:
            if e.tbl_id:
                raise
            return computing._calc_error(e)
        except Exception as e:
            return computing._calc_error(e)

    if sp is None:
        term = q.get("term") or ind or None
        return {
            "status": "unknown_indicator",
            "indicator": term,
            "supported": list(indicators.specs()),
            **lookup.data_gap(term),
        }

    if (cond := q.get("unsupported_condition")) and not q.get("dynamic_spec"):
        return computing._unsplit(sp["name"], cond)

    survey = (q.get("asked") or {}).get("survey")
    if survey and not dyn and (alt := indicators.alt_spec(sp, survey, year=q.get("year"))):
        if sex in ("남", "여") and not any(s.get("by_sex") for s in alt["sources"]):
            return {
                "status": "unknown_indicator",
                "indicator": alt["name"],
                "reason": f"{survey} {alt['name']} 자료는 성별로 나뉘어 있지 않아 "
                "질문한 성별의 값을 낼 수 없습니다.",
            }
        sp = alt
        if not any(s.get("age_dim") for s in alt["sources"]):
            if ages and any(s.get("years") for s in alt["sources"]):
                return {
                    "status": "band_mismatch",
                    "indicator": alt["name"],
                    "reason": "해당 연도 자료에서 질문한 연령 구간을 확인할 수 없습니다.",
                }
            ages = None
        if kind not in ("value", "trend", "compare", "rank"):
            kind = "value"

    def calc(rs, at=None, how=None):
        at, how = at or q, how or kind
        if sp["method"] == "lookup":
            return indicator_values._compute_lookup(at, sp, how, rs, year, sex, ages)
        months = at.get("months")
        token = None
        if months and lookup.MONTHS.get() is None and not at.get("start_year"):
            # 인구는 한 시점의 값: 물은 달이면 KOSIS 월별 자료의 그달 말 값으로 계산한다
            token = lookup.MONTHS.set((months[0], months[1]))
        try:
            result = indicator_values._compute_population(
                at, sp["name"], how, rs, year, sex, ages, hi
            )
        finally:
            if token is not None:
                lookup.MONTHS.reset(token)
        if months and result.get("status") == "ok":
            for r in indicator_values._leaves(result):
                if r.get("year") and not r.get("as_of"):
                    monthly_values._annual_note(r, sp["name"], months)
        return result

    def calc_since(region):
        return combined_values.compute_region_trend(region, q, year, calc)

    try:
        together = computing._together(q, sp, kind, regions, ages, calc, calc_since)
        if together and together.get("status") == "ok":
            result = together
        elif kind == "trend" and len(regions) > 1 and q.get("aggregate") != "sum":
            result = indicator_values._combine(
                [calc_since(r) for r in regions[: computing.MAX_TREND_REGIONS]], by="region"
            )
            if result.get("status") == "ok" and len(regions) > computing.MAX_TREND_REGIONS:
                result["split"][0].setdefault("notes", []).append(
                    f"지역이 많아 앞의 {computing.MAX_TREND_REGIONS}곳만 연도별로 봤습니다"
                )
        elif kind == "trend" and len(regions) > 1:
            result = indicator_values._sum_region_periods([calc([r]) for r in regions], q)
        elif kind in ("value", "compare") and len(regions) > 1:
            result = combined_values.compute_existing_regions(regions, year, calc)
        else:
            result = calc(regions)
    except StatsTableMissing as e:
        if e.tbl_id:
            raise
        return computing._calc_error(e)
    except Exception as e:
        return computing._calc_error(e)

    if together and together.get("status") == "not_additive" and result.get("status") == "ok":
        for r in indicator_values._leaves(result):
            r["apart"] = together["reason"]
            note = (
                f"{together['reason']} {ro(q.get('group') or '묶음')} 묶지 않고 지역마다 답했습니다"
            )
            r["notes"] = [note, *(r.get("notes") or [])]
    if dyn:
        result["method"] = "dynamic"
        if area := dyn.get("area"):
            indicator_values.label_area(result, area)
    if result.get("status") == "unknown_indicator" and "gap" not in result:
        result["gap"] = "not_collected"
    for r in indicator_values._leaves(result):
        if r.get("series"):
            indicator_values._add_yearly_change(r)
            indicator_values._add_trend_facts(r)
        r["asked"] = {**(q.get("asked") or {}), "top": q.get("top")}
    if result.get("status") == "out_of_range":
        result.setdefault("asked_year", q.get("end_year") or year)
    term = q.get("term")
    if result.get("status") == "ok" and term and indicators.canonical_name(term) == sp["name"]:
        if note := computing.basis_note(sp, term):
            for r in indicator_values._leaves(result):
                r["notes"] = [note] + r.get("notes", [])
        elif indicators._norm(term) != indicators._norm(sp["name"]):
            for r in indicator_values._leaves(result):
                note = f"{josa(wording.repr_q(term), '을를')} {ro(sp['name'])} 보고 답했습니다"
                r["notes"] = [note] + r.get("notes", [])
    if result.get("status") == "ok" and (q.get("asked") or {}).get("stage") and sp.get("stages"):
        computing._add_stages(result, sp)
    # 연령 칸이 없는 표라 연령 말을 빼고 계산했으면(ignore_ages) 연령 안내를 붙이지 않는다
    ages_ignored = bool((q.get("dynamic_spec") or {}).get("ignore_ages"))
    group = None if ages_ignored else q.get("age_group")
    if result.get("status") == "ok" and group and group.get("basis"):
        note = computing.age_basis_note(group)
        for r in indicator_values._leaves(result):
            if note not in r.get("notes", []):
                r["notes"] = [note] + r.get("notes", [])
    if result.get("status") == "ok" and not ages_ignored and (note := q.get("age_note")):
        for r in indicator_values._leaves(result):
            if note not in r.get("notes", []):
                r["notes"] = [note] + r.get("notes", [])
    if (
        (group := q.get("group"))
        and result.get("status") == "ok"
        and "values" in result
        and "group_members" not in result  # 묶음을 한 덩어리로 견준 값은 만든 지역을 따로 밝힌다
    ):
        names = ", ".join(v["region"] for v in result["values"])
        scope = f"{_josa(group, '은는')} {names} 기준입니다."
        result["answer_note"] = " ".join(filter(None, [scope, result.get("answer_note")]))
    if refusal:
        return indicator_values._limit_result(refusal, result)
    return result
