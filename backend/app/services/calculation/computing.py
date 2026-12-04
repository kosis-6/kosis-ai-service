"""조건으로 값을 계산하는 진입점(compute)과 안내 문구 덧붙이기."""

import logging
import re
from importlib import import_module
from uuid import uuid4

from app.core.config import get_settings
from app.services.calculation import grouped, indicator_values
from app.services.calculation.values import indicator_calculation, monthly_values
from app.services.language import agegroup
from app.services.language.josa import josa, ro
from app.services.observability import flow
from app.services.presentation import wording
from app.services.qa.patterns import (
    AGE_DECADE_PART,
    DECADE_PART,
    TFR_MEANING,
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
        return monthly_values._with_months(q)
    if (
        q.get("months")
        and not q.get("dated_months")
        and q.get("dynamic_spec")
        and not q["dynamic_spec"].get("monthly_sources")
    ):
        return monthly_values._with_months({**q, "months_each": [list(q["months"][:2])]})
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
    return indicator_calculation.calculate_indicator(q)


_MOVED = {
    "MONTH_END": "app.services.calculation.values.monthly_values",
    "MONTH_POINT": "app.services.calculation.values.monthly_values",
    "_annual_note": "app.services.calculation.values.monthly_values",
    "_annual_only": "app.services.calculation.values.monthly_values",
    "_month_ends": "app.services.calculation.values.monthly_values",
    "_month_label": "app.services.calculation.values.monthly_values",
    "_month_points_ok": "app.services.calculation.values.monthly_values",
    "_with_months": "app.services.calculation.values.monthly_values",
    "months_asked": "app.services.calculation.values.monthly_values",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
