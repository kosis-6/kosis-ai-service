"""조건으로 값을 계산하는 진입점(compute)과 안내 문구 덧붙이기."""

import logging
import re
from uuid import uuid4

from app.core.config import get_settings
from app.core.stats_db import StatsTableMissing
from app.services.calculation import cross_indicator, grouped, indicator_values, region_share
from app.services.language import agegroup
from app.services.language.josa import josa, ro
from app.services.observability import flow
from app.services.presentation import wording
from app.services.qa import correction, parsing
from app.services.qa.patterns import (
    AGE_DECADE_PART,
    AGE_SEX,
    BIRTH_PAIR_NOTE,
    BIRTH_RATIO_OPPOSITE,
    CROSS_DYNAMIC,
    DECADE_PART,
    HALF,
    MONTH_ONE,
    MONTH_SPAN,
    PEOPLE_INDICATOR,
    QUARTER,
    TFR_MEANING,
    _josa,
)
from app.services.retrieval import slots
from app.services.review import substitute
from app.services.statistics import indicators, lookup

logger = logging.getLogger(__name__)


def _unsplit(indicator, cond):
    """사전으로 답하지 않고 그 조건으로 나뉜 통계표를 찾는다 (unknown_indicator → 통계표 찾기)"""
    return {
        "status": "unknown_indicator",
        "indicator": indicator,
        "reason": f"{indicator} 자료는 '{cond}' 조건으로 나뉘어 있지 않아 "
        "그 조건으로 나뉜 통계표를 찾아야 합니다.",
    }


MAX_TREND_REGIONS = 20


def born_ages(q, latest):
    born = q["born"]
    ref = q.get("end_year") or q.get("year") or latest
    bands = slots.birth_ages([tuple(b) for b in born["spans"]], ref)
    if not bands:
        return None
    q["ages"] = [list(b) for b in bands]
    q["age_group"] = {
        "expr": born["expr"],
        "range": " · ".join(slots.age_label(*b) for b in bands),
        "basis": f"{ref}년 기준 만 나이",
    }
    if q.get("type") == "trend":
        q["age_group"].update(
            range="조회 연도별 만 나이", basis="각 연도에서 출생연도를 뺀 만 나이"
        )
    return bands


def basis_note(sp, term):
    terms = {indicators._norm(t) for t in sp.get("basis_terms") or []}
    return sp.get("basis_note") if indicators._norm(term) in terms else None


def stage_of(sp, value):
    """지표 사전의 경계값에 따라 수치가 속한 단계를 반환한다."""
    stages = sorted(sp.get("stages") or [], key=lambda stage: stage["at"])
    if not stages or value is None:
        return None
    met = [stage for stage in stages if value >= stage["at"]]
    stage = met[-1] if met else stages[0]
    label = f"{stage['name']}({stage['at']:g}{sp.get('unit') or ''} 이상)"
    return f"{label}에 해당합니다" if met else f"{label}에 못 미칩니다"


def _add_stages(result: dict, spec: dict) -> None:
    for leaf in indicator_values._leaves(result):
        if leaf.get("unit") != spec.get("unit") or leaf.get("change_from"):
            continue
        rows = leaf.get("values") or leaf.get("series") or leaf.get("ranking") or [leaf]
        for row in rows:
            if stage := stage_of(spec, row.get("value")):
                row["stage"] = stage
        if (rule := spec.get("stages_rule")) and any(row.get("stage") for row in rows):
            leaf["notes"] = [rule, *(leaf.get("notes") or [])]


def age_basis_note(group):
    basis = group["basis"].replace(" (", " · ").replace(")", "")
    return (
        f"{josa(wording.repr_q(group['expr']), '은는')} {ro(group['range'])} 계산했습니다 ({basis})"
    )


def decade_part_note(question):
    """'20대 후반'처럼 초반·중반·후반으로 말한 연령의 계산 기준."""
    said = []
    for m in AGE_DECADE_PART.finditer(agegroup.native_to_digits(question)):
        if int(m[1]) % 10 == 0:
            lo, hi = DECADE_PART[m[2]]
            band = f"{int(m[1]) + lo}~{int(m[1]) + hi}세"
            said.append(f"{josa(wording.repr_q(m[0]), '은는')} {ro(band)} 계산했습니다")
    if not said:
        return None
    return f"{', '.join(said)} (초반 0~3세 · 중반 4~6세 · 후반 7~9세)"


NO_SEX_SPLIT = frozenset({"성비", "여자 인구 비율", "남자 인구 비율", "세대당 인구", "인구밀도"})
SEX_TOTAL_CELL = re.compile(r"(성별) 계(?=[,)])")
SEX_SPLIT_KINDS = ("value", "trend", "compare", "rank")


def _splits_by_sex(q):
    if q.get("type") not in SEX_SPLIT_KINDS or q.get("sex") in ("남", "여"):
        return False
    sp = (
        q["dynamic_spec"]
        if indicator_values._dynamic_fits(q)
        else indicators.spec(q.get("indicator"))
    )
    if sp is None or sp["name"] in NO_SEX_SPLIT:
        return False
    if sp.get("method") == "lookup":
        if lookup.MONTHS.get() is not None and any(
            s.get("by_sex") for s in sp.get("monthly_sources") or []
        ):
            return True
        if (
            q.get("months")
            and sp.get("monthly_sources")
            and q["type"] in ("value", "compare")
            and len(q.get("regions") or []) <= 1
        ):
            return True
        return any(s.get("by_sex") for s in sp["sources"]) and not lookup.needs_split(sp, "계")
    return True


def months_asked(question):
    out = []
    for m in MONTH_SPAN.finditer(question):
        a, b = int(m[1]), int(m[2])
        if 1 <= a <= b <= 12:
            out.append((a, b))
    rest = MONTH_SPAN.sub(" ", question)
    for word, span in HALF.items():
        if word in rest:
            out.append(span)
    for m in QUARTER.finditer(rest):
        q = int(m[1])
        out.append((q * 3 - 2, q * 3))
    for m in MONTH_ONE.finditer(rest):
        if 1 <= (a := int(m[1])) <= 12:
            out.append((a, a))
    return [list(x) for x in dict.fromkeys(out)]


MONTH_POINT = re.compile(r"\d{1,2}\s*월\s*(?:말|기준|현재|\d+\s*일)")
MONTH_END = re.compile(r"(?<![\d개])(\d{1,2})\s*월\s*(?:말|기준|현재)")


def _month_ends(question, parsed):
    """인구 계산 지표는 한 시점의 값이라 '3월 말 · 3월 기준 · 3월 현재'도 그달 말 값을 묻는다"""
    sp = indicators.spec(parsed.get("indicator") or "")
    if not (sp and sp.get("method") == "computed"):
        return []
    found = (int(m[1]) for m in MONTH_END.finditer(question))
    return [[m, m] for m in dict.fromkeys(found) if 1 <= m <= 12]


def _month_points_ok(question, parsed):
    """질문의 달을 계산에 붙이는가. 인구 계산 지표는 한 시점의 값이라 '3월' · '3월 말' 모두 그달
    말 값이다 (KOSIS 월별 인구). 다른 지표의 '3월 말 · 3월 기준'은 그달의 값이 아니라 시점 말이다"""
    sp = indicators.spec(parsed.get("indicator") or "")
    if sp and sp.get("method") == "computed":
        return True
    return not MONTH_POINT.search(question)


def _month_label(m0, m1):
    return f"{m0}월" if m0 == m1 else f"{m0}~{m1}월"


def _annual_only(name):
    """인구 계산 지표: 한 달을 물으면 KOSIS 월별 자료의 그달 말 값이고(기준 시점 as_of),
    그 값을 받지 못했거나 여러 달을 물으면 연간(12월 말) 값이다 (lookup 지표는 월별 자료를
    쓰거나 값 없음으로 끝난다)"""
    if name in ("인구 구성", indicators.AGE_BANDS):
        return True
    sp = indicators.spec(name or "")
    return bool(sp) and sp.get("method") != "lookup"


def _annual_note(r, name, months=None):
    """달을 물었는데 연간 값으로 답했다고 밝힌다. 인구는 한 시점의 값이라 여러 달을 더하지 않는다"""
    if months and months[0] != months[1]:
        why = f"한 시점의 값이라 여러 달({_month_label(*months[:2])})을 더할 수 없어"
    else:
        why = "그달 월별 자료가 없어"
    note = f"{josa(name, '은는')} {why} {r['year']}년 연간 값으로 답했습니다"
    if note not in (r.get("notes") or []):
        r.setdefault("notes", []).append(note)


def _with_months(q):
    months = q.get("months_each") or []
    if each := correction._each_month_end(q, months):
        q, months = {**q, "months_each": each}, each
    if len(months) > 1:
        parts = [compute({**q, "months_each": [m]}) for m in months]
        return indicator_values._combine(parts, by="month")
    m0, m1 = months[0]
    token = lookup.MONTHS.set((m0, m1))
    try:
        result = compute(
            {
                **q,
                "months_each": None,
                "months": None,
                "asked": {**(q.get("asked") or {}), "latest": False},
            }
        )
    finally:
        lookup.MONTHS.reset(token)
    for r in indicator_values._leaves(result):
        if r.get("year") and _annual_only(r.get("indicator")):
            # 인구 계산 지표의 실제 시점은 기준 시점(as_of: 그달 말)이다. 없으면 연간 값이다
            if not r.get("as_of"):
                _annual_note(r, r.get("indicator") or "", (m0, m1))
        elif r.get("year"):
            r["as_of"] = f"{r['year']}년 {_month_label(m0, m1)}"
            r["month_label"] = _month_label(m0, m1)
            r["months"] = [m0, m1]
            summed = "을 더한 값" if m1 > m0 else ""
            r.setdefault("notes", []).append(
                f"KOSIS 월별 자료의 {_month_label(m0, m1)} 값{summed}입니다"
            )
    return result


# 묶음(지역마다 다른 연도)으로 답하는 질문: 값을 하나씩 내 나란히 놓는 질문뿐이다
PAIR_KINDS = ("value", "compare")


def compute(q):
    pairs = (q.get("pairs") or []) if q.get("type") in PAIR_KINDS else []
    if len(pairs) > 1:
        # 묶음마다 지역과 연도가 함께 다르다: 묶음 하나씩 값으로 계산해 나란히
        asked = {k: v for k, v in (q.get("asked") or {}).items() if k != "latest"}
        base = {**q, "pairs": None, "type": "value", "start_year": None, "end_year": None}
        parts = [compute(indicator_values._pair_question(base, pair, asked)) for pair in pairs]
        if q.get("aggregate") == "sum":
            return indicator_values._sum_pairs(pairs, parts, q.get("indicator"))
        return indicator_values._pairs_answered(pairs, parts)
    if q.get("months_each"):
        return _with_months(q)
    if (
        q.get("months")
        and not q.get("dated_months")
        and q.get("dynamic_spec")
        and not q["dynamic_spec"].get("monthly_sources")
    ):
        return _with_months({**q, "months_each": [list(q["months"][:2])]})
    if (born := q.get("born")) and len(born["spans"]) > 1:
        spans = []
        for lo, hi in sorted(born["spans"]):
            if spans and lo <= spans[-1][1] + 1:
                spans[-1][1] = max(hi, spans[-1][1])
            else:
                spans.append([lo, hi])
        if len(spans) > 1:
            return indicator_values._combine(
                [
                    compute(
                        {
                            **q,
                            "born": {
                                "expr": f"{lo}~{hi}년생" if lo != hi else f"{lo}년생",
                                "spans": [[lo, hi]],
                            },
                        }
                    )
                    for lo, hi in spans
                ]
            )
    if q.get("split_sex") and _splits_by_sex(q):
        if spec := q.get("dynamic_spec"):
            # 계산식은 칸을 고를 때 '성별 계'로 적었다
            formula = SEX_TOTAL_CELL.sub(r"\1 남 · 여", spec.get("formula") or "")
            q = {**q, "dynamic_spec": {**spec, "formula": formula}}
        parts = [compute({**q, "sex": s, "split_sex": False}) for s in ("남", "여")]
        return indicator_values._with_larger(indicator_values._combine(parts), q)
    result = _compute(q)
    result = _original_census_value(q, result)
    asked = q.get("asked") or {}
    if asked.get("birth_explain") and result.get("status") == "ok":
        for r in indicator_values._leaves(result):
            if TFR_MEANING not in r.setdefault("notes", []):
                r["notes"].insert(0, TFR_MEANING)
    if (
        asked.get("latest")
        and not q.get("year")
        and (result.get("status") == "out_of_range" or _monthly_empty(result))
    ):
        retry = _compute({**q, "asked": {**asked, "latest": False}})
        if retry.get("status") == "ok":
            result = retry
    elif asked.get("latest") and not q.get("year") and result.get("as_of") and "ranking" in result:
        annual = _compute({**q, "asked": {**asked, "latest": False}})
        if (annual.get("total_regions") or 0) > (result.get("total_regions") or 0):
            annual["skipped_month"] = result["as_of"]
            result = annual
    if (missing := asked.get("survey_missing")) and result.get("status") == "ok":
        sp = indicators.spec(q.get("indicator"))
        own = " · ".join(indicators.source_surveys(sp)) if sp else ""
        if own:
            result["lead"] = (
                f"{josa(sp['name'], '은는')} {ro(own)}만 공표되어 {missing} 기준 값은 없습니다."
            )
            result["lead_basis"] = f"{own} 기준"
    if survey := asked.get("survey"):
        _add_default_value(q, result)
        if result.get("status") != "ok" and (reason := result.get("reason")):
            if not reason.startswith(survey):
                result["reason"] = f"{survey} {reason}"
    _add_latest_note(q, result)
    _add_definition_note(result)
    if result.get("sub_future") and not q.get("guess"):
        result["status"] = "out_of_range"
    return _substituted(q, result)


def _original_census_value(q, result):
    """주민등록 자료 수록 전이면 같은 연도의 검증된 인구총조사 판을 조회한다."""
    year = q.get("year")
    asked = q.get("asked") or {}
    span = result.get("available_years") or []
    if (
        result.get("status") != "out_of_range"
        or len(span) != 2
        or not isinstance(year, int)
        or not isinstance(span[0], int)
        or year >= span[0]
        or q.get("type") != "value"
        or q.get("indicator") != "총인구"
        or q.get("grounded") is not True
        or any(
            q.get(k)
            for k in (
                "dynamic_spec",
                "ages",
                "born",
                "months",
                "start_year",
                "end_year",
                "also_asked",
                "cross",
            )
        )
        or len(q.get("indicators") or []) > 1
        or any(asked.get(k) for k in ("survey", "survey_missing", "registered_population"))
    ):
        return result
    sp = indicators.spec(q["indicator"])
    if not sp or not (
        edition := indicators.alt_spec(sp, "인구총조사", year=year, exact_edition=True)
    ):
        return result
    census = indicator_values._compute_lookup(
        q, edition, "value", q.get("regions") or [], year, q.get("sex") or "계", None
    )
    if census.get("status") != "ok" or census.get("value") is None:
        return result
    census["lead_basis"] = "인구총조사 기준"
    flow.add("동일 연도 자료", "ok", f"{year}년 인구총조사 · {census['tbl_id']}")
    return census


def _dong_labels():
    try:
        return lookup._dim_labels(substitute.DONG_TABLE, "c1")
    except Exception as e:  # 표가 아직 적재되지 않음 등
        logger.warning("읍면동 목록 읽기 실패 → 지역 대안 없음: %s: %s", type(e).__name__, e)
        return []


def _substituted(q, result):
    """답변 불가면 조건 하나를 가장 가까운 것으로 바꿔 한 번 더 계산한다 (대안 답변)"""
    if not get_settings().alternative_answer:
        return result
    if q.get("dynamic_spec"):
        # 표 경로의 후보 표 하나를 계산하는 중이다: 여기서 바꾸면 다른 후보를 다 보기 전에 그 표
        # 혼자 조건을 바꿔 '성공'이 된다. 표 경로는 후보를 모두 정확히 계산해 본 뒤 자기 대안
        # 단계(dynamic_indicator._substituted)로 간다
        return result
    if rest := result.get("rest_regions"):
        # 여러 지역 중 그해에 없던 지역을 빼고 남은 한 지역 (calc_existing): 그 지역의 값 질문으로
        q = {**q, "regions": rest, "type": "value"}
    swap = substitute.plan(q, result, _dong_labels)
    if swap is None:
        return result
    again = compute({**q, **swap.change, "substituted": True})
    if again.get("status") != "ok" and (
        more := substitute.follow(swap, {**q, **swap.change}, again)
    ):
        swap = more  # 생긴 해에도 수집 자료가 없으면 자료가 있는 첫해로 (같은 조건을 한 번 더)
        again = compute({**q, **swap.change, "substituted": True})
    if again.get("status") != "ok":
        flow.add(
            "대안 답변", "실패", f"{swap.name} {swap.before} → {swap.after}: {again.get('status')}"
        )
        return result
    flow.add("대안 답변", "ok", f"{swap.name} {swap.before} → {swap.after}")
    marked = substitute.mark(again, swap)
    if rest:
        # 뺀 지역 안내(물은 해 기준)와 판정 요약의 '자료 없는 지역'을 바꾼 답에도 남긴다
        absent = [n for n in result.get("notes") or [] if n not in (marked.get("notes") or [])]
        marked["notes"] = [*absent, *(marked.get("notes") or [])]
        marked["absent_regions"] = result.get("absent_regions")
    if (swap.name == "연도" and result.get("status") == "out_of_range") or swap.name == "연령":
        # 사전 표에 물은 해 · 연령 구간이 없을 뿐, 다른 통계표에는 있을 수 있다.
        # 대안을 내기 전에 통계표를 먼저 찾는다 (ask_session._table_for_asked_year)
        marked["changed_condition"]["tables_first"] = True
        # 통계표에서는 물은 조건 그대로 찾는다 (응답의 parsed 에는 바꾼 조건이 덮인다)
        marked["changed_condition"]["asked"] = {k: q.get(k) for k in swap.change}
    return marked


def _monthly_empty(result):
    if result.get("status") != "ok":
        return False
    leaves = [r for r in indicator_values._leaves(result) if r.get("as_of")]
    vals = [
        v.get("value", v.get("count"))
        for r in leaves
        for v in (r.get("values") or r.get("ranking") or r.get("parts") or [r])
    ]
    return bool(leaves) and all(v is None for v in vals)


def _add_latest_note(q, result):
    if result.get("status") != "ok" or q.get("prediction"):
        return
    asked_year = q.get("year") and not q.get("year_filled")
    for r in indicator_values._leaves(result):
        if r.get("series"):
            if q.get("end_year"):
                continue
            last = r["series"][-1]
            when = last.get("as_of") or f"{last['year']}년"
            name = r.get("indicator") or "이"
            note = f"{name} 자료는 {when}이 가장 최근입니다"
        elif asked_year:
            continue
        elif r.get("as_of") or r.get("year"):
            note = f"가장 최근 자료인 {wording._when(r)} 기준으로 답했습니다"
            if month := r.get("skipped_month"):
                note = (
                    f"가장 최근 연간 자료인 {wording._when(r)} 기준으로 답했습니다. "
                    f"최신 달({month}) 자료는 행정구역 개편으로 일부 지역이 달라 쓰지 않았습니다"
                )
            elif r.get("as_of"):
                r["notes"] = [n for n in r.get("notes", []) if "KOSIS 월별 자료의" not in n]
        else:
            continue
        if note not in (notes := r.setdefault("notes", [])):
            notes.append(note)


def _add_definition_note(result):
    if result.get("status") != "ok":
        return
    for r in indicator_values._leaves(result):
        if r.get("method") == "dynamic" or r.get("status", "ok") != "ok":
            continue
        if r.get("indicator") == "총인구" and r.get("survey"):
            continue
        sp = indicators.spec(r.get("indicator"))
        if not sp or not (definition := sp.get("definition")):
            continue
        notes = r.setdefault("notes", [])
        if not any(definition in n for n in notes):
            notes.insert(0, definition)


def _add_default_value(q, result):
    if result.get("status") != "ok" or result.get("value") is None or q.get("type") != "value":
        return
    asked = {k: v for k, v in (q.get("asked") or {}).items() if k not in ("survey", "latest")}
    other = _compute({**q, "asked": asked, "year": result.get("year")})
    if other.get("status") != "ok" or other.get("value") is None:
        return
    when = f"{result['year']}년 " if result.get("year") else ""
    value = wording._val(other["value"], other.get("unit", ""))
    result.setdefault("notes", []).append(f"{when}주민등록인구 기준으로는 {value}입니다")


CALC_ERROR_TEXT = "계산하는 중에 문제가 생겨 답하지 못했습니다. 잠시 후 다시 질문해 주세요."


def _calc_error(e: Exception) -> dict:
    error_id = uuid4().hex[:8]
    logger.error("계산 중 오류 [%s]", error_id, exc_info=e)
    return {"status": "error", "reason": CALC_ERROR_TEXT, "error_id": error_id}


def _together(q, sp, kind, regions, ages, calc, trend) -> dict | None:
    """묶어 부른 지역을 한 덩어리로 계산한 결과. 묶음이 없거나, 건수 하나의 합계(지역마다의 값을
    함께 보이는 indicator_values._sum_regions)면 None"""
    units = grouped.units(q, kind, regions)
    if not units or any(q.get(k) for k in ("months", "months_each", "dated_months")):
        return None
    if sp["method"] == "lookup":
        counted, diff_unit = lookup.kind_of(sp) == "count", lookup.diff_unit(sp)
    else:
        ind = indicators._get_indicator(sp["name"], ages)[1]
        if ind is None:
            return None
        counted, diff_unit = ind["kind"] == "count", indicators._diff_unit(ind)
    if len(units) == 1 and kind == "value" and counted:
        return None
    return grouped.compute(units, q, kind, calc, trend, diff_unit)


def _compute(q):
    lookup.refresh_if_reloaded()
    kind = q.get("type")
    ind = q.get("indicator") or ""
    regions = q.get("regions") or []
    sex = q.get("sex") or "계"
    ages = [tuple(a) for a in q.get("ages") or []] or None
    lo, hi = indicators._data_years()
    year = q.get("year") or hi
    if q.get("born"):
        ages = born_ages(q, hi)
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
            return _calc_error(e)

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
                compute(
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
        if (shared := region_share.compute(q, compute)) is not None:
            return shared
    if q.get("cross"):
        if cond := q.get("unsupported_condition"):
            return _unsplit(ind, cond)
        if q["cross"].get("dynamic"):
            return {
                "status": CROSS_DYNAMIC,
                "indicator": ind,
                "reason": f"{josa(ind, '은는')} 지표 사전에 없는 값이 섞여 있어 "
                "통계표에서 찾아 계산해야 합니다.",
            }
        result = cross_indicator.compute(q, compute)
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
            return _calc_error(e)
        except Exception as e:
            return _calc_error(e)

    if sp is None:
        term = q.get("term") or ind or None
        return {
            "status": "unknown_indicator",
            "indicator": term,
            "supported": list(indicators.specs()),
            **lookup.data_gap(term),
        }

    if (cond := q.get("unsupported_condition")) and not q.get("dynamic_spec"):
        return _unsplit(sp["name"], cond)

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
                    _annual_note(r, sp["name"], months)
        return result

    def calc_existing(rs):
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

    def calc_since(r):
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

    try:
        together = _together(q, sp, kind, regions, ages, calc, calc_since)
        if together and together.get("status") == "ok":
            result = together
        elif kind == "trend" and len(regions) > 1 and q.get("aggregate") != "sum":
            result = indicator_values._combine(
                [calc_since(r) for r in regions[:MAX_TREND_REGIONS]], by="region"
            )
            if result.get("status") == "ok" and len(regions) > MAX_TREND_REGIONS:
                result["split"][0].setdefault("notes", []).append(
                    f"지역이 많아 앞의 {MAX_TREND_REGIONS}곳만 연도별로 봤습니다"
                )
        elif kind == "trend" and len(regions) > 1:
            result = indicator_values._sum_region_periods([calc([r]) for r in regions], q)
        elif kind in ("value", "compare") and len(regions) > 1:
            result = calc_existing(regions)
        else:
            result = calc(regions)
    except StatsTableMissing as e:
        if e.tbl_id:
            raise
        return _calc_error(e)
    except Exception as e:
        return _calc_error(e)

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
        if note := basis_note(sp, term):
            for r in indicator_values._leaves(result):
                r["notes"] = [note] + r.get("notes", [])
        elif indicators._norm(term) != indicators._norm(sp["name"]):
            for r in indicator_values._leaves(result):
                note = f"{josa(wording.repr_q(term), '을를')} {ro(sp['name'])} 보고 답했습니다"
                r["notes"] = [note] + r.get("notes", [])
    if result.get("status") == "ok" and (q.get("asked") or {}).get("stage") and sp.get("stages"):
        _add_stages(result, sp)
    # 연령 칸이 없는 표라 연령 말을 빼고 계산했으면(ignore_ages) 연령 안내를 붙이지 않는다
    ages_ignored = bool((q.get("dynamic_spec") or {}).get("ignore_ages"))
    group = None if ages_ignored else q.get("age_group")
    if result.get("status") == "ok" and group and group.get("basis"):
        note = age_basis_note(group)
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
