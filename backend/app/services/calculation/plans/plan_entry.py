from __future__ import annotations

import re
from typing import Any

from app.services.calculation.plans import plan_handoff, plan_intake, plan_maker, plan_ops
from app.services.retrieval import table_guide
from app.services.statistics import indicators

TIMES = re.compile(r"몇\s*배")

SHARE = re.compile(r"비율|비중|퍼센트|%")


async def plan_question(
    question: str, parsed: dict, found: dict | None = None, trace: dict | None = None
) -> dict:
    """질문 한 문장으로 계산 단계에 넘길 계획을 만든다 (지표가 여럿인 복합 질문 포함).

    A 는 이어 묻기를 완전한 질문 한 문장으로 다시 써서 넘긴다. 지표 나누기는 서비스의 통계표
    찾기가, 계산 순서는 연산 LLM(plan_ops: 서비스의 복합 계획기에 지역 이름을 허용한 것)이 하고,
    B 는 그 계획의 조회마다 표 · 칸을 채운다. 순서는 지금 서비스의 복합 경로(composite.answer)와
    같다.

    1. 통계표 찾기로 지표를 나누고 지표마다 후보 표를 받는다 (found 가 있으면 그것을 쓴다).
    2. 연산 LLM 이 계산 순서를 짠다. 연산이 하나뿐인 질문(차이 · 순위)도 계산 단계에 연산을
       넘겨야 하므로 서비스의 복합 판별(is_composite)을 거치지 않는다. 계획을 못 짜면 지표와
       지역이 하나 이하일 때만 조회 한 단계짜리 계획으로 넘긴다. 지역이 둘 이상인데 계획을 못
       짜면 연산을 빠뜨린 채 넘기지 않고 plan_failed 로 돌려 기존 경로가 답하게 한다.
    3. make_plan 으로 표 · 칸을 채우고, to_handoff 로 계산 단계 형식으로 바꾼다.

    Args:
        question: 해석을 마친 질문 한 문장.
        parsed: 질문 조건 (regions · year · sex · ages · level · asked).
        found: 이미 받은 통계표 찾기 결과. 없으면 새로 찾는다.
        trace: 처리 기록.

    Returns:
        plan_handoff.to_handoff 의 결과. 지표를 못 찾거나 계산 순서를 못 짜면 status cannot.
    """
    trace = {} if trace is None else trace
    if found is None:
        session = table_guide.new_search_session()
        found = await table_guide.find_tables(question, session, None, None)
    handoff = (found or {}).get("handoff") or {}
    targets = [t for t in handoff.get("targets") or [] if (t.get("scope") or "in") == "in"]
    if not targets:
        return {"status": "cannot", "reason": "no_table", "failed": []}
    unsplit = unsplit_condition(parsed)
    one = parsed.get("indicator") if len(targets) == 1 and not unsplit else None
    targets = [_named(t, one, use_dict=not unsplit) for t in targets]
    record: dict[str, Any] = {"spans": [t.get("span") or t.get("question") for t in targets]}
    trace["plan_entry"] = record
    plan = await plan_ops.plan(question, record["spans"], parsed, record)
    if plan is not None:
        record["route"] = "plan"
        _pin_regions(plan, parsed)
        if fixed := times_scale(question, plan) or share_scale(question, plan):
            record.setdefault("fixed", []).extend(fixed)
    elif len(targets) == 1 and len(parsed.get("regions") or []) <= 1:
        record["route"] = "single"
        plan = plan_intake.single_plan({"targets": targets, "parsed": parsed})
    if plan is None:
        record["route"] = "failed"
        return {"status": "cannot", "reason": "plan_failed", "failed": []}
    record["steps"] = plan["steps"]
    result = await plan_maker.make_plan(plan, targets, parsed, question, trace)
    return plan_handoff.to_handoff(result, parsed)


def unsplit_condition(parsed: dict) -> bool:
    """질문에 사전 지표로는 나눌 수 없는 조건이 붙었는지 본다.

    '혼인 지속기간 20년 이상 이혼 건수'처럼 사전 지표(이혼 건수)가 담지 못한 조건을 물으면 질문
    이해 단계가 unsupported_condition 을 남긴다. 그때 사전 지표로 내면 조건을 뺀 전체 값이 나오므로
    검색 후보에서 조건에 맞는 칸을 고르게 한다. 사전에 없는 조건을 담은 지표 정의(dynamic_spec)가
    있으면 그대로 사전으로 낸다.
    """
    return bool(parsed.get("unsupported_condition")) and not parsed.get("dynamic_spec")


def _named(target: dict, name: str | None = None, *, use_dict: bool = True) -> dict:
    """지표 꾸러미의 이름을 채운다.

    이름이 비었으면 질문 조건의 지표 이름(name)을 쓰고, 그 이름이 사전에 있으면 dict 에 사전
    이름을 채운다. 통계표 찾기의 지표 꾸러미는 사전 지표여도 dict 가 비어 올 때가 있어, 비우면
    사전으로 낼 지표가 검색으로 넘어간다. use_dict 가 거짓이면 dict 를 비워 검색으로 넘긴다.
    """
    span = target.get("span") or name
    if not use_dict:
        return {**target, **({"span": span} if span else {}), "dict": None}
    if not span:
        return target
    return {**target, "span": span, "dict": target.get("dict") or dict_name(str(span))}


def dict_name(span: str) -> str | None:
    """지표 이름의 사전 이름. 없으면 지역 이름을 뺀 이름으로 한 번 더 찾는다.

    통계표 찾기는 지역끼리 견주는 질문의 지표를 '서울 사망자 수' · '부산 사망자 수'처럼 지역을 붙여
    나누므로, 그대로 찾으면 사전의 '사망자 수'를 놓친다.
    """
    if sp := indicators.spec(span):
        return sp["name"]
    bare = span
    for start, end, _ in sorted(indicators.region_mentions(span), reverse=True):
        rest = re.sub(r"^\s*의\s", " ", bare[end:])
        bare = bare[:start] + rest
    bare = " ".join(bare.split())
    if bare == span or not bare:
        return None
    sp = indicators.spec(bare)
    return sp["name"] if sp else None


def _pin_regions(plan: dict, parsed: dict) -> None:
    """질문에 지역이 있으면 모든 지역('all')을 가져오는 조회를 그 지역으로 좁힌다.

    순위 · 조건 거르기 · 고르기가 있으면 모든 지역이 필요하므로 그대로 둔다.
    (composite.answer 와 같다.)
    """
    asked = [r for r in parsed.get("regions") or [] if r]
    steps = plan.get("steps") or []
    if not asked or any(s.get("op") in ("rank", "filter", "pick") for s in steps):
        return
    for s in steps:
        if s.get("op") == "get" and s.get("regions", "all") == "all":
            s["regions"] = list(asked)


def times_scale(question: str, plan: dict) -> list[str]:
    """'몇 배'를 물은 비율은 배율 그대로 낸다 (scale 100 → 1).

    연산 LLM 의 규칙은 '비율이면 scale 100'뿐이라 '출생아 수는 사망자 수의 몇 배'에도 100 을 붙여
    1.2배가 120 으로 나온다. 그 비율로 지역을 거르는 단계가 있으면 거르는 기준값도 같은 배율로 적혀
    있으므로 건드리지 않는다.

    Returns:
        고친 내용 목록.
    """
    if not TIMES.search(question):
        return []
    fixed = []
    for i, s in _free_ratios(plan):
        if float(s.get("scale") or 1) != 1:
            fixed.append(f"step {i}: scale {s['scale']} → 1 ('몇 배')")
            s["scale"] = 1
    return fixed


def share_scale(question: str, plan: dict) -> list[str]:
    """'비율 · 비중 · 퍼센트'를 물은 비율은 %로 낸다 (scale 100, unit %).

    연산 LLM 이 scale 을 비우면 계산 단계는 1 로 계산해 95% 가 0.95 로 나온다. '몇 배'를 물었으면
    times_scale 이 맡으므로 건드리지 않는다. 그 비율로 지역을 거르는 단계가 있으면 그대로 둔다.

    Returns:
        고친 내용 목록.
    """
    if TIMES.search(question) or not SHARE.search(question):
        return []
    fixed = []
    for i, s in _free_ratios(plan):
        if float(s.get("scale") or 1) != 100:
            fixed.append(f"step {i}: scale {s.get('scale')} → 100 ('비율')")
            s["scale"] = 100
        s["unit"] = "%"
    return fixed


def _free_ratios(plan: dict) -> list[tuple[int, dict]]:
    """지역을 거르는 데 쓰이지 않는 비율(combine ratio) 단계들."""
    steps = plan.get("steps") or []
    filtered = {s.get("of") for s in steps if s.get("op") == "filter"}
    return [
        (i, s)
        for i, s in enumerate(steps)
        if s.get("op") == "combine" and s.get("how") == "ratio" and i not in filtered
    ]
