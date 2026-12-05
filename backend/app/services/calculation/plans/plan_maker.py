from __future__ import annotations

from uuid import uuid4

from app.services.calculation.plans import plan_binding, plan_search_binding
from app.services.retrieval import table_guide

REASONS = ("period_unsupported", "category_unsupported", "no_table", "plan_failed")


async def make_plan(
    plan: dict, targets: list[dict], parsed: dict, question: str, trace: dict | None = None
) -> dict:
    """계획의 get 단계마다 표 · 칸을 채워 계산 단계에 넘길 결과를 만든다.

    사전으로 채우고(bind_plan), 사전으로 안 되는 단계는 검색 후보에서 LLM 이 고른다(bind_search).

    Args:
        plan: 연산 순서(steps · answer)가 담긴 계획.
        targets: 지표 꾸러미 (span · dict · candidates).
        parsed: 질문 조건.
        question: 사용자 질문.
        trace: 처리 기록. 주면 plan_binding 에 검색 점수 · 고른 표 · 최종 결과를 나눠 담는다.

    Returns:
        finish 의 결과.
    """
    bound, _ = plan_binding.bind_plan(plan, targets, parsed)
    targets = await fill_candidates(bound, targets, question)
    bound, search_log = await plan_search_binding.bind_search(bound, targets, parsed, question)
    result = finish(name_roles(bound))
    if trace is not None:
        trace["plan_binding"] = {
            "search_scores": [
                {k: r[k] for k in ("step", "candidates", "dropped") if k in r} for r in search_log
            ],
            "picked": picked(bound),
            "final": result,
        }
    return result


async def fill_candidates(plan: dict, targets: list[dict], question: str) -> list[dict]:
    """검색으로 넘어간 지표 가운데 후보 표가 없는 것만 검색해 후보를 채운다.

    A 결과(from_a)로 시작하면 지표 꾸러미에 검색 후보가 없다. 사전으로 되는 지표는 검색하지 않으므로
    사전 지표만 묻는 질문은 검색(과 그 안의 LLM)을 부르지 않는다.

    Args:
        plan: bind_plan 을 거친 계획 (get 단계의 bind.route).
        targets: 지표 꾸러미.
        question: 사용자 질문. 지표 꾸러미에 question 이 없을 때 검색어로 쓴다.

    Returns:
        후보를 채운 새 지표 꾸러미 목록.
    """
    out = [dict(t) for t in targets]
    need = {
        s.get("indicator")
        for s in plan.get("steps") or []
        if s.get("op") == "get" and (s.get("bind") or {}).get("route") == "search"
    }
    for k in need:
        if isinstance(k, int) and 0 <= k < len(out) and not out[k].get("candidates"):
            out[k]["candidates"] = await search_candidates(out[k].get("question") or question)
    return out


async def search_candidates(question: str) -> list[dict]:
    """서비스의 통계표 찾기로 후보 표를 찾는다 (검색 점수 순, 지표가 여럿이면 합쳐서).

    세션은 부를 때마다 새로 만든다. 같은 세션을 쓰면 다른 질문의 되묻기를 이어받을 수 있다.
    """
    found = await table_guide.find_tables(question, f"plan-binding-{uuid4().hex}", None, None)
    seen: set[str] = set()
    out: list[dict] = []
    for t in ((found or {}).get("handoff") or {}).get("targets") or []:
        if (t.get("scope") or "in") != "in":
            continue
        for c in t.get("candidates") or []:
            if c.get("tbl_id") and c["tbl_id"] not in seen:
                seen.add(c["tbl_id"])
                out.append(c)
    return out[: table_guide.MAX_CANDIDATES]


def name_roles(plan: dict) -> dict:
    """연산 단계에 비교 기준과 비율의 분자 · 분모를 이름으로 붙인다.

    a · b 순서로만 정해지던 역할을 계산 단계가 바로 읽게 한다. 기존 키는 그대로 둔다.
    - combine ratio: numerator(a) · denominator(b)  (a ÷ b)
    - combine diff · which_larger: base(b)  (a − b, a 와 b 비교)
    - change: base(from)  (from → to)
    - filter above · below: base(전국 또는 {"from_step": k})
    """
    steps = []
    for s in plan.get("steps") or []:
        s = dict(s)
        op, how = s.get("op"), s.get("how")
        if op == "combine" and how == "ratio":
            s.update(numerator=s.get("a"), denominator=s.get("b"))
        elif op == "combine" and how in ("diff", "which_larger"):
            s["base"] = s.get("b")
        elif op == "change":
            s["base"] = s.get("from")
        elif op == "filter":
            key, value = next(iter((s.get("cond") or {"": None}).items()))
            if key in ("above", "below"):
                s["base"] = value
        steps.append(s)
    return {**plan, "steps": steps}


def finish(plan: dict) -> dict:
    """표를 채운 계획이 계산할 수 있는지 판정한다.

    get 단계가 하나라도 못 채워지면 그 값을 쓰는 단계도 계산할 수 없다. 답 단계가 계산되면 ok,
    답 단계는 안 되지만 계산할 수 있는 get 이 남으면 partial, 하나도 없으면 cannot 이다.

    Returns:
        status(ok · partial · cannot), plan, failed(못 채운 get 단계마다 step · indicator · reason
        · detail), usable(계산할 수 있는 단계 번호). cannot 이면 reason 도 담는다.
    """
    steps = plan.get("steps") or []
    failed = [_failure(i, s) for i, s in enumerate(steps) if s.get("op") == "get" and not _ready(s)]
    broken: set[int] = set()
    bad = {f["step"] for f in failed}
    for i, s in enumerate(steps):
        if i in bad or any(r in broken for r in _refs(s)):
            broken.add(i)
    usable = [i for i in range(len(steps)) if i not in broken]
    answer = (plan.get("answer") or {}).get("step", len(steps) - 1)
    out = {"plan": plan, "failed": failed, "usable": usable}
    if answer not in broken:
        return {"status": "ok", **out}
    if any(steps[i].get("op") == "get" for i in usable):
        return {"status": "partial", **out}
    return {"status": "cannot", "reason": failed[0]["reason"], **out}


def picked(plan: dict) -> list[dict]:
    """get 단계마다 고른 표 · 항목 · 필터와 고른 길(사전 · 대체 출처 · 검색)."""
    out = []
    for i, s in enumerate(plan.get("steps") or []):
        if s.get("op") != "get":
            continue
        bind = s.get("bind") or {}
        row = {"step": i, "indicator": s.get("label"), "route": bind.get("route")}
        row.update(
            {k: s[k] for k in ("table", "item", "filters", "age_codes", "ratio") if s.get(k)}
        )
        out.append(row)
    return out


def _ready(s: dict) -> bool:
    return bool(s.get("table")) or (s.get("bind") or {}).get("route") == "dict_population"


def _failure(i: int, s: dict) -> dict:
    bind = s.get("bind") or {}
    reason = bind.get("cannot") if bind.get("cannot") in REASONS else "plan_failed"
    detail = {k: bind[k] for k in ("reason", "problems", "spans", "error") if bind.get(k)}
    return {"step": i, "indicator": s.get("label"), "reason": reason, "detail": detail}


def _refs(s: dict) -> list[int]:
    """한 단계가 값을 가져다 쓰는 앞 단계 번호들."""
    refs = [s[k] for k in ("of", "a", "b") if isinstance(s.get(k), int)]
    regions = s.get("regions")
    if isinstance(regions, dict) and isinstance(regions.get("from_step"), int):
        refs.append(regions["from_step"])
    for base in (s.get("cond") or {}).values():
        if isinstance(base, dict) and isinstance(base.get("from_step"), int):
            refs.append(base["from_step"])
    return refs
