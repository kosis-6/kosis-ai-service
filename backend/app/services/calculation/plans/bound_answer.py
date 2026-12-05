from __future__ import annotations

from typing import Any

from app.services import qa
from app.services.calculation import composite, plan_exec
from app.services.calculation.plans import composite_result, plan_entry, plan_ops
from app.services.calculation.plans.bound_lookup import BoundLookup
from app.services.calculation.plans.plan_validation import PlanError
from app.services.observability import flow, progress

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
        if problems := plan_ops.missing_years(question, steps, parsed):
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
        if all(s["op"] in ("get", "rank") for s in steps):
            share = plan_entry.SHARE.search(question) and not plan_entry.TIMES.search(question)
            if share and out.unit != "%":
                raise PlanError(
                    "plan_failed", None, "요청한 비율을 계산할 수 있는 칸을 찾지 못했습니다."
                )
    except PlanError as e:
        trace["bound_execution_error"] = {"step": e.step, "code": e.code, "reason": e.why}
        return _unavailable(parsed, trace, e.code, e.why)

    at = plan["answer"]["step"]
    last_step = plan["steps"][at]
    level = parsed.get("level") or "시도"
    result = composite_result._result(out, read, level)
    if last_step["op"] == "get" and len(out.rows) == 1:
        if len(out.periods()) > 1:
            points = next(iter(out.rows.values()))
            result["series"] = [{"year": int(p), "value": points[p]} for p in sorted(points)]
            qa._add_yearly_change(result)
            qa._add_trend_facts(result)
        elif cell := out.meta.get("source_cell"):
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
