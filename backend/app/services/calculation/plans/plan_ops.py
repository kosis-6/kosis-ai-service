from __future__ import annotations

import json
import re

from app.agent import plan_steps
from app.prompts import plan_ops as prompt
from app.services.calculation import composite
from app.services.calculation.plans import composite_result
from app.services.language import timeref
from app.services.llm import llm_calls, search_llm

MODEL = composite.MODEL


MAX_TOKENS = composite.MAX_TOKENS


ATTEMPTS = 2


SPAN = re.compile(r"부터|~|∼|사이|동안")


@llm_calls.staged("plan_ops")
async def _ask(text: str) -> dict | None:
    result, _ = await search_llm.ask_json(MODEL, prompt.SYSTEM, text, prompt.SCHEMA, MAX_TOKENS)
    try:
        out = json.loads(result.content)
    except (TypeError, ValueError):
        return None
    return out if isinstance(out, dict) else None


async def plan(question: str, spans: list[str], parsed: dict, record: dict) -> dict | None:
    """계산 순서(steps)를 연산 LLM 에게 받는다. 틀리면 틀린 점을 알려 한 번 더 받는다.

    서비스의 복합 계획기(composite.plan)와 같은 검사 · 보정을 거치고, 질문에 나온 지역 이름을 쓸 수
    있어 지역 비교('부산과 대구 차이')도 짠다. 대신 질문에 없는 지역을 쓰면 틀린 것으로 본다.

    Args:
        question: 질문.
        spans: 지표 이름 목록 (계획의 지표 번호가 가리킨다).
        parsed: 질문 조건 (regions).
        record: 처리 기록 (raw · problems · fixed).

    Returns:
        steps 와 answer 를 담은 계획. 쓸 수 없으면 None.
    """
    problems: list[str] = []
    when = asked_period(parsed)
    period = f"\n질문 해석에서 정한 시점: {when}" if when else ""
    for _ in range(ATTEMPTS):
        raw = await _ask(composite.user_text(question, spans, problems or None) + period)
        record.setdefault("raw", []).append(raw)
        if raw is None:
            problems = ["JSON 이 아님"]
            continue
        steps, problems = plan_steps.normalize(raw.get("steps"), len(spans), raw.get("answer"))
        if steps is not None:
            fixed = plan_steps.ground_comparison(question, steps, spans)
            fixed = fixed or plan_steps.ground_combine(question, steps)
            fixed = [*fixed, *plan_steps.ground_change(question, steps, spans)]
            if fixed:
                record.setdefault("fixed", []).extend(fixed)
            problems = [
                *unasked_years(question, steps, parsed),
                *missing_years(question, steps, parsed, (raw.get("answer") or {}).get("step")),
                *unasked_regions(question, steps, parsed),
            ]
            if not problems:
                return {"steps": steps, "answer": raw.get("answer") or {}}
        record.setdefault("problems", []).append(problems)
    return None


def unasked_years(question: str, steps: list[dict], parsed: dict | None = None) -> list[str]:
    """질문에 숫자로 없는 연도를 쓴 계획의 틀린 점 (composite.plan 과 같은 검사).

    질문이 구간('2020년부터 2024년까지', '2020~2024년')을 말하면 그 사이 해도 질문에 있는
    것으로 본다.
    """
    years = {
        str(year)
        for step in steps
        for year in [
            *composite_result._years(step.get("years")),
            step.get("from"),
            step.get("to"),
        ]
        if isinstance(year, (str, int)) and timeref.BARE_YEAR.fullmatch(str(year))
    }
    if extra := years - allowed_years(question, parsed or {}):
        return [f"질문에 없는 연도: {', '.join(sorted(extra))}. latest-N을 사용하세요."]
    return []


def asked_period(parsed: dict) -> str:
    """질문 해석(A)이 정한 시점을 연산 LLM 에게 알릴 글. 정한 시점이 없으면 빈 글.

    '작년' · '5년 전'처럼 질문에 숫자가 없어도 A 가 해를 정해 두므로, 그 해를 계획에 쓰게 알린다.
    끝이 열린 기간('2019년 대비 최근')은 시작 해와 최신 자료를 함께 읽으라고 적는다.
    """
    asked = parsed.get("asked") or {}
    lo, hi, year = parsed.get("start_year"), parsed.get("end_year"), parsed.get("year")
    if asked.get("recent"):
        return f"최근 {asked['recent']}년"
    if isinstance(lo, int) and isinstance(hi, int):
        return f"{lo}~{hi}년"
    if isinstance(lo, int):
        return f"{lo}년부터 최신 자료까지"
    if isinstance(year, int):
        return f"{year}년"
    return "최신 자료" if asked.get("latest") else ""


def allowed_years(question: str, parsed: dict) -> set[str]:
    """계획에 숫자로 적어도 되는 해.

    질문에 적힌 해(구간이면 그 사이 해까지)이고, 질문에 해가 없으면 질문 해석이 정한 해다. 질문
    해석이 '최근' · '최근 N년'으로 본 질문은 비워 latest-N 으로 적게 한다.
    """
    if years := asked_years(question):
        return years
    asked = parsed.get("asked") or {}
    if asked.get("latest") or asked.get("recent"):
        return set()
    lo, hi = parsed.get("start_year"), parsed.get("end_year")
    if isinstance(lo, int) and isinstance(hi, int) and lo <= hi:
        return {str(y) for y in range(lo, hi + 1)}
    return {str(y) for y in (parsed.get("year"), lo) if isinstance(y, int)}


def anchor_years(question: str, parsed: dict) -> set[int]:
    """계획이 꼭 읽어야 하는 해.

    질문에 숫자로 적힌 해이고, 없으면 질문 해석이 정한 해 · 시작 해 · 끝 해다. 구간은 양 끝만
    넣는다. 사이 해를 읽을지(추이인지 두 해 변화인지)는 연산 LLM 이 정한다. 질문 해석이 상대
    시점('최근' · '최근 N년')으로 본 질문은 비운다.
    """
    if said := {int(y) for y in timeref.BARE_YEAR.findall(question)}:
        return said
    asked = parsed.get("asked") or {}
    if asked.get("latest") or asked.get("recent"):
        return set()
    keys = ("year", "start_year", "end_year")
    return {parsed[k] for k in keys if isinstance(parsed.get(k), int)}


def answer_steps(steps: list[dict], at: int) -> set[int]:
    """답에 값이나 지역·비교 기준을 제공하는 단계의 번호를 모은다."""
    used = set()
    pending = [at]
    while pending:
        i = pending.pop()
        if not 0 <= i < len(steps) or i in used:
            continue
        used.add(i)
        step = steps[i]
        refs = [step.get(k) for k in ("of", "a", "b")]
        regions = step.get("regions")
        if isinstance(regions, dict):
            refs.append(regions.get("from_step"))
        for value in (step.get("cond") or {}).values():
            if isinstance(value, dict):
                refs.append(value.get("from_step"))
        pending.extend(ref for ref in refs if isinstance(ref, int))
    return used


def missing_years(
    question: str, steps: list[dict], parsed: dict, at: int | None = None, *, resolved=False
) -> list[str]:
    """최종 답에 쓰는 조회가 질문 해석에서 정한 기간을 충족하는지 확인한다."""
    if not steps:
        return []
    at = len(steps) - 1 if at is None else at
    if not 0 <= at < len(steps):
        return []
    reads = [
        set(composite_result._years(steps[i].get("years")))
        for i in sorted(answer_steps(steps, at))
        if steps[i]["op"] == "get"
    ]
    want = anchor_years(question, parsed)
    read = set().union(*reads)
    if missing := sorted(str(y) for y in want if str(y) not in read):
        return [f"조회 계획이 확정된 연도 {', '.join(missing)}를 읽지 않음"]
    asked = parsed.get("asked") or {}
    recent = asked.get("recent")
    if isinstance(recent, int) and recent > 1:
        offsets = {f"latest-{n}" for n in range(1, recent)} | {"latest"}
        if steps[at]["op"] == "change":
            offsets = {f"latest-{recent - 1}", "latest"}
        for years in reads:
            if offsets <= years:
                continue
            if resolved and years and all(y.isdigit() for y in years):
                last = max(map(int, years))
                needed = {str(last - int(y[7:])) if y != "latest" else str(last) for y in offsets}
                if needed <= years:
                    continue
            return [f"최근 {recent}년을 계산하는 데 필요한 상대 연도가 빠짐"]
    open_period = asked.get("latest") or (
        parsed.get("type") == "trend" and parsed.get("start_year") and not parsed.get("end_year")
    )
    if (
        len(want) == 1
        and not open_period
        and any(years - {str(next(iter(want)))} for years in reads)
    ):
        return [f"최종 답에 쓰는 조회는 확정된 연도 {next(iter(want))}를 사용해야 함"]
    return []


def unasked_regions(question: str, steps: list[dict], parsed: dict) -> list[str]:
    """질문에 없는 지역 이름을 쓴 계획의 틀린 점.

    질문 글이나 질문 조건의 지역(parsed.regions)에 있는 이름만 쓸 수 있다. '부산'과 '부산광역시'처럼
    한쪽이 다른 쪽을 품으면 같은 지역으로 본다.
    """
    asked = [str(r) for r in parsed.get("regions") or [] if r]
    out = []
    for i, s in enumerate(steps):
        regs = s.get("regions")
        if not isinstance(regs, list):
            continue
        for name in regs:
            known = name in question or any(name in a or a in name for a in asked)
            if not known:
                out.append(f"step {i}: 질문에 없는 지역 '{name}'")
    return out


def asked_years(question: str) -> set[str]:
    """질문에 숫자로 적힌 해. 구간을 말하면 그 사이 해까지."""
    said = sorted({int(y) for y in timeref.BARE_YEAR.findall(question)})
    if len(said) == 2 and SPAN.search(question):
        return {str(y) for y in range(said[0], said[1] + 1)}
    return {str(y) for y in said}
