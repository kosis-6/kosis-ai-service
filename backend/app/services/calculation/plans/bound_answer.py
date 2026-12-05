from __future__ import annotations

from typing import Any

from app.services import qa
from app.services.calculation import analysis, composite, plan_exec
from app.services.calculation.plans import composite_result, plan_entry, plan_ops
from app.services.calculation.plans.bound_lookup import BoundLookup
from app.services.calculation.plans.plan_validation import PlanError, Table
from app.services.observability import flow, progress
from app.services.table_binding.dynamic import dynamic_schema

COMBINE = {"ratio", "sum", "diff", "which_larger"}
REGIONAL = {"rank", "filter", "parent", "pick"}
REASONS = {
    "no_table": "요청한 지표와 조건에 맞는 통계표나 항목을 찾지 못했습니다.",
    "period_unsupported": "후보 통계표가 요청한 기간을 지원하지 않습니다.",
    "category_unsupported": "후보 통계표가 요청한 지역 단위나 분류를 지원하지 않습니다.",
    "plan_failed": "질문의 조건을 반영한 계산 계획을 만들지 못했습니다.",
}


def eligible(parsed: dict, found: dict) -> bool:
    handoff = found.get("handoff") or {}
    targets = handoff.get("targets") or []
    return (
        handoff.get("status") in ("ok", "partial_match")
        and bool(targets)
        and all((t.get("scope") or "in") == "in" for t in targets)
        and not found.get("clarify")
        and not any(parsed.get(key) for key in ("months", "months_each", "ytd"))
    )


def _list(value: Any) -> list:
    return value if isinstance(value, list) else [value]


def _year_exprs(years: list) -> list[str]:
    years = list(map(str, years))
    if len(years) > 2 and all(y.isdigit() for y in years):
        ints = list(map(int, years))
        if ints == list(range(ints[0], ints[-1] + 1)):
            return [f"{ints[0]}~{ints[-1]}"]
    return years


def execution_plan(handoff: dict, parsed: dict) -> tuple[dict, list[dict]]:
    """B가 넘긴 단계 ID와 공통 조건을 기존 계산기의 입력으로 바꾼다."""
    raw = handoff.get("steps") or []
    positions = {step["id"]: i for i, step in enumerate(raw)}
    if len(positions) != len(raw) or handoff.get("answer_step") not in positions:
        raise PlanError("bad_plan", None, "계획의 단계 ID나 최종 단계가 올바르지 않습니다.")

    def ref(step_id: str) -> int:
        if step_id not in positions:
            raise PlanError("bad_plan", None, "계획이 존재하지 않는 단계를 참조합니다.")
        return positions[step_id]

    def from_step(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: ref(v) if k == "from_step" else from_step(v) for k, v in value.items()}
        return value

    common = handoff.get("common") or {}
    regional = any(
        s["op"] in REGIONAL or (s["op"] == "aggregate" and s.get("over") == "regions") for s in raw
    )
    single_lookup = len(raw) == 1 and raw[0]["op"] in ("lookup", "population")
    steps, reads = [], []
    for s in raw:
        op = s["op"]
        if op in ("lookup", "population"):
            regions = s.get("regions")
            if not regions and common.get("region"):
                regions = _list(common["region"])
            if not regions or (regions == "all" and not regional):
                regions = parsed.get("regions") or (["전국"] if not regional else "all")
            years = _year_exprs(s.get("years") or _list(common.get("year") or "latest"))
            sex = s.get("sex")
            if single_lookup:
                regions = parsed.get("regions") or regions
                sex = parsed.get("sex") or sex
                if parsed.get("start_year") and parsed.get("end_year"):
                    years = [f"{parsed['start_year']}~{parsed['end_year']}"]
                elif isinstance(parsed.get("year"), int) and parsed.get("type") != "trend":
                    years = [str(parsed["year"])]
            steps.append(
                {
                    "op": "get",
                    "indicator": len(reads),
                    "regions": from_step(regions),
                    "years": years,
                    **({"sex": sex} if sex else {}),
                }
            )
            reads.append({**s, "unit": s.get("unit") or common.get("unit")})
            continue
        step = {k: from_step(v) for k, v in s.items() if k != "id"}
        if op in COMBINE:
            left, right = ("numerator", "denominator") if op == "ratio" else ("a", "b")
            step.update(op="combine", how=op, a=ref(s.get(left)), b=ref(s.get(right)))
        if "of" in step:
            step["of"] = ref(s["of"])
        steps.append(step)
    return {
        "indicators": reads,
        "steps": steps,
        "answer": {"step": positions[handoff["answer_step"]]},
    }, reads


def spans_years(out: Table) -> bool:
    """답 단계가 두 해 이상을 담았는지 (여러 해 값이거나 두 해를 견준 변화).

    질문 해석(A)이 기간의 흐름(trend)으로 본 질문에 계획이 한 해 값만 내면, 틀린 답을 내지 않고
    멈추는 데 쓴다. 계획을 못 짜 조회 한 번으로 넘어간 경우가 여기에 걸린다.
    """
    periods = out.periods()
    return len(periods) > 1 or any("→" in str(p) for p in periods)


def value_kind(unit: str) -> str:
    """단위로 본 값의 종류 (기존 추이 답과 같은 count · ratio · value)."""
    if unit == "%":
        return "ratio"
    return "count" if unit in dynamic_schema.COUNT_UNITS else "value"


def as_trend(
    result: dict, out: Table, steps: list[dict], at: int, tables: list[Table], sex: str
) -> bool:
    """계산기가 낸 값은 보존하고, 지역별 시계열을 답변이나 차트에 연결한다."""
    last = steps[at]
    is_change = last["op"] == "change"
    source = tables[last["of"]] if is_change else out
    read = steps[last["of"]] if is_change else last
    if not is_change and last["op"] not in ("get", "combine"):
        return False
    span = out.periods()[0] if is_change and out.periods() else ""
    ends = [int(p) for p in span.split("→") if p.isdigit()]
    unit = source.unit or ""
    parts = []
    for region, points in source.rows.items():
        years = sorted(int(p) for p, v in points.items() if p.isdigit() and v is not None)
        if len(ends) == 2:
            years = [y for y in years if min(ends) <= y <= max(ends)]
        if len(years) < 2:
            return False
        part = _trend_part(source, region, years, points, read.get("sex") or sex)
        for key in ("source", "basis", "tbl_id", "url", "extra_sources"):
            if key in result:
                part[key] = result[key]
        parts.append(part)
    if not parts:
        return False
    series_result = (
        parts[0]
        if len(parts) == 1
        else {
            "status": "ok",
            "split_by": "region",
            "split": parts,
            "indicator": source.label or source.indicator or "",
            "unit": unit,
        }
    )
    if is_change:
        result["trend_chart_data"] = series_result
    else:
        for key in ("value", "ranking", "values", "order", "total_regions"):
            result.pop(key, None)
        result.update(series_result, year=None, as_of=None)
    return True


def _trend_part(source: Table, region: str, years: list[int], points: dict, sex: str) -> dict:
    series = [{"year": year, "value": points[str(year)]} for year in years]
    unit = source.unit or ""
    kind = value_kind(unit)
    first, end = series[0]["value"], series[-1]["value"]
    diff = round(analysis.change(first, end), 3)
    change: dict[str, Any] = {
        "from_year": years[0],
        "to_year": years[-1],
        "diff": int(diff) if kind == "count" and float(diff).is_integer() else diff,
        "diff_unit": "%p" if kind == "ratio" else unit,
    }
    if kind != "ratio" and first:
        change.update(rate=round(analysis.growth_rate(first, end), 2), rate_unit="%")
    result = {
        "status": "ok",
        "region": region,
        "indicator": source.label or source.indicator or "",
        "series": series,
        "change": change,
        "kind": kind,
        "unit": unit,
        "sex": sex,
    }
    qa._add_yearly_change(result)
    qa._add_trend_facts(result)
    return result


def _unavailable(parsed: dict, trace: dict, reason: str, message: str, *, partial=False) -> dict:
    status = "partial_match" if partial else "missing_data"
    flow.add("표·칸 계산 계획", reason, message)
    return {
        "status": status,
        "answer": message,
        "parsed": parsed,
        "trace": trace,
        "sources": [],
        "result": {"status": status, "reason": message, "plan_reason": reason, "final": True},
    }


async def answer(question: str, parsed: dict, found: dict, trace: dict) -> dict:
    progress.now(progress.COMPUTE)
    handoff = await plan_entry.plan_question(question, parsed, found, trace)
    trace["plan_handoff"] = handoff
    if handoff.get("status") != "ok":
        failures = handoff.get("failed") or []
        reason = handoff.get("reason") or next(
            (f["reason"] for f in failures if f.get("reason")), "plan_failed"
        )
        partial = handoff.get("status") == "partial"
        message = REASONS.get(reason, REASONS["plan_failed"])
        if partial:
            message = f"계산에 필요한 자료 중 일부를 찾지 못했습니다. {message}"
        return _unavailable(parsed, trace, reason, message, partial=partial)

    try:
        plan, reads = execution_plan(handoff, parsed)
        steps = plan["steps"]
        at = plan["answer"]["step"]
        if problems := plan_ops.missing_years(question, steps, parsed, at, resolved=True):
            raise PlanError("period_unsupported", None, problems[0])
        if parsed.get("type") == "rank" and not any(s["op"] == "rank" for s in steps):
            raise PlanError("plan_failed", None, "요청한 순위를 계산하는 단계가 없습니다.")
        aggregate = composite.requested_aggregate(question) or parsed.get("aggregate")
        if aggregate and not any(
            s["op"] == "aggregate" and s.get("how") == aggregate for s in steps
        ):
            raise PlanError("plan_failed", None, "요청한 집계 방식이 계산 계획에 없습니다.")
        need_national = any(
            (step.get("cond") or {}).get(key) == "전국"
            for step in plan["steps"]
            if step["op"] == "filter"
            for key in ("above", "below")
        )
        read = BoundLookup(reads, {**parsed, "need_national": need_national})
        out, all_tables = await plan_exec.run(
            plan, read, trace, up=composite_result.up_region, strict_combine=True
        )
        if parsed.get("type") == "trend" and not spans_years(out):
            raise PlanError("plan_failed", None, "질문이 물은 기간의 흐름을 계산하지 않았습니다.")
        if all(s["op"] in ("get", "rank") for s in steps):
            share = plan_entry.SHARE.search(question) and not plan_entry.TIMES.search(question)
            if share and out.unit != "%":
                raise PlanError(
                    "plan_failed", None, "요청한 비율을 계산할 수 있는 칸을 찾지 못했습니다."
                )

        last_step = steps[at]
        if last_step["op"] in ("get", "change", "rank"):
            expected = plan_ops.anchor_years(question, parsed)
            recent = (
                (parsed.get("asked") or {}).get("recent") if parsed.get("type") == "trend" else None
            )
            for row in out.rows.values():
                years = {
                    int(p)
                    for period, value in row.items()
                    if value is not None
                    for p in period.split("→")
                    if p.isdigit()
                }
                if expected and not expected <= years:
                    raise PlanError(
                        "period_unsupported", at, "계산 결과에 요청한 연도가 빠졌습니다."
                    )
                if isinstance(recent, int) and recent > 1 and years:
                    last_year = max(years)
                    wanted = {last_year - recent + 1, last_year}
                    if last_step["op"] != "change":
                        wanted = set(range(last_year - recent + 1, last_year + 1))
                    if not wanted <= years:
                        raise PlanError(
                            "period_unsupported", at, "결과가 요청한 최근 기간을 채우지 못했습니다."
                        )

        level = parsed.get("level") or "시도"
        result = composite_result._result(out, read, level)
        sex = parsed.get("sex") or "계"
        made_trend = as_trend(result, out, steps, at, all_tables, sex)
        if (
            parsed.get("type") == "trend"
            and last_step["op"] in ("get", "combine")
            and not made_trend
        ):
            raise PlanError("plan_failed", at, "지역별 추이를 표시할 연도별 값이 부족합니다.")
    except PlanError as e:
        trace["bound_execution_error"] = {"step": e.step, "code": e.code, "reason": e.why}
        return _unavailable(parsed, trace, e.code, e.why)

    if not made_trend and last_step["op"] == "get":
        if len(out.rows) == 1 and (cell := out.meta.get("source_cell")):
            result["source_cell"] = cell
    if last_step.get("how") == "ratio" and len(out.rows) == 1 and len(out.periods()) == 1:
        operands = []
        for key in ("a", "b"):
            table = all_tables[last_step[key]]
            if len(table.rows) == 1:
                region = next(iter(table.rows))
                operands.append(
                    {"label": table.label, "unit": table.unit, "value": table.single(region)}
                )
        if len(operands) == 2:
            result.update(operands=operands, scale=last_step.get("scale", 1))
    result["notes"] += composite_result._times(all_tables)
    result["steps_text"] = plan_exec.describe_steps(plan["steps"], all_tables)
    if result.get("year") and not qa._says_year(question):
        qa._add_latest_note(parsed, result)
    names = list(dict.fromkeys(step["label"] for step in reads if step.get("label")))
    conditions = {**parsed, "grounded": True}
    if len(names) == 1 and not conditions.get("indicator"):
        conditions["indicator"] = names[0]
    if len(names) > 1:
        conditions["indicators"] = names
    if last_step["op"] == "get" and last_step.get("sex"):
        result["sex"] = last_step["sex"]
    flow.add("표·칸 계산 계획", "ok", result["steps_text"])
    return {
        "status": "ok",
        "parsed": conditions,
        "result": result,
        "trace": trace,
        "answer": f"{qa.summary(result)}\n\n{qa.render(result)}".strip(),
        "sources": qa.sources(result),
    }
