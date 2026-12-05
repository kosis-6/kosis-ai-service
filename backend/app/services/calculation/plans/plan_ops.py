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
    expected = required_years(question, parsed)
    period = f"\n질문 해석에서 확정한 연도: {', '.join(sorted(expected))}" if expected else ""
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
                *missing_years(question, steps, parsed),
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
    if extra := years - required_years(question, parsed or {}):
        return [f"질문에 없는 연도: {', '.join(sorted(extra))}. latest-N을 사용하세요."]
    return []


def required_years(question: str, parsed: dict) -> set[str]:
    years = asked_years(question)
    if years:
        return years
    if (parsed.get("asked") or {}).get("latest"):
        return set()
    lo, hi = parsed.get("start_year"), parsed.get("end_year")
    if isinstance(lo, int) and isinstance(hi, int) and lo <= hi:
        return {str(y) for y in range(lo, hi + 1)}
    year = parsed.get("year")
    return {str(year)} if isinstance(year, int) else set()


def missing_years(question: str, steps: list[dict], parsed: dict) -> list[str]:
    """확정된 기간이 조회 단계에서 빠지거나 최신으로 바뀌는 것을 막는다."""
    expected = required_years(question, parsed)
    if not expected:
        return []
    covered = set()
    allows_relative = (parsed.get("asked") or {}).get("latest")
    for i, step in enumerate(steps):
        if step.get("op") != "get":
            continue
        years = set(composite_result._years(step.get("years")))
        if not allows_relative and any(y.startswith("latest") for y in years):
            return [f"step {i}: 확정된 연도 {', '.join(sorted(expected))}를 써야 합니다."]
        if not allows_relative and (extra := years - expected):
            return [f"step {i}: 조회 기간이 확정된 연도를 벗어남 ({', '.join(sorted(extra))})"]
        covered.update(years)
    if missing := expected - covered:
        return [f"조회 계획에 확정된 연도가 빠짐: {', '.join(sorted(missing))}"]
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
