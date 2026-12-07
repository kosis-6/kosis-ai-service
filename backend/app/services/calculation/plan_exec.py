from __future__ import annotations

from importlib import import_module

from app.services.calculation.plans import plan_operations, plan_validation
from app.services.language.josa import josa

OPS = ("get", "change", "combine", "rank", "filter", "pick", "aggregate", "parent")


CHANGE_HOW = ("diff", "rate", "ratio")


COMBINE_HOW = ("diff", "ratio", "sum", "which_larger")


FILTER_KEYS = ("ge", "gt", "le", "lt", "above", "below", "top_pct", "bottom_pct")


AGG_HOW = ("mean", "median", "sum", "max", "min")


AGG_OVER = ("regions", "years")


AGG_KO = {"mean": "평균", "median": "중앙값", "sum": "합", "max": "최댓값", "min": "최솟값"}


MAX_RANGE_YEARS = 11


MAX_STEPS = 8


MAX_GETS = 4


NATION = "전국"


COND_WORDS = {
    "ge": "{} 이상인",
    "gt": "{}보다 큰",
    "le": "{} 이하인",
    "lt": "{}보다 작은",
    "above": "{}보다 높은",
    "below": "{}보다 낮은",
    "top_pct": "상위 {}%에 드는",
    "bottom_pct": "하위 {}%에 드는",
}


def describe_step(s: dict, t: plan_validation.Table) -> str:
    """실행한 단계 하나를 그 결과 표로 설명한다.

    계획이 적은 설명(why)이 아니라 코드가 실제로 한 일을 적는다. 두 시점 값의 증감률을 '증가율의
    변화'로 적지 않게 한다.
    """
    name = t.label or t.indicator or "값"
    op = s["op"]
    if op in ("get", "change"):
        ps = t.periods()
        when = " · ".join(ps) if len(ps) <= 3 else f"{ps[0]}~{ps[-1]}, {len(ps)}개 시점"
        return f"{name} ({when})"
    if op == "rank":
        low = bool(s.get("ascending"))
        size = f"{s['top']}곳" if s.get("top") else f"{s.get('top_pct')}%"
        return f"{name} {'낮은' if low else '높은'} 순 {'하위' if low else '상위'} {size}"
    if op == "filter":
        key, arg = next(iter((s.get("cond") or {"": ""}).items()))
        return f"{josa(name, '이가')} {COND_WORDS.get(key, '{}').format(arg)} 지역"
    if op == "pick":
        return f"앞 단계가 남긴 지역의 {name}"
    if op == "parent":
        return "앞 단계 지역이 속한 시도"
    if op == "aggregate":
        agg = t.meta.get("agg") or {}
        if agg.get("over") == "years" and (ps := agg.get("periods")):
            return f"{name} ({ps[0]}~{ps[-1]})"
        return f"{name} ({len(agg.get('members') or [])}곳)"
    return name


def describe_steps(steps: list[dict], results: list[plan_validation.Table]) -> str:
    return " → ".join(
        f"{i + 1}. {describe_step(s, t)}"
        for i, (s, t) in enumerate(zip(steps, results, strict=False))
    )


def parent(t: plan_validation.Table, up: plan_validation.Up | None) -> plan_validation.Table:
    """지역들을 속한 시도로 바꾼다.

    순서는 처음 나온 순이고 겹치면 한 번만 남긴다. 시도마다의 시군구는 meta의 parent에 담는다.
    """
    if up is None:
        raise plan_validation.PlanError("bad_plan", None, "상위 지역을 찾을 수 없음 (up 없음)")
    members: dict[str, list[str]] = {}
    unknown = []
    for r in t.regions():
        if r == NATION:
            continue
        if (sido := up(r)) is None:
            unknown.append(r)
            continue
        members.setdefault(sido, []).append(r)
    if not members:
        raise plan_validation.PlanError(
            "missing_data", None, f"속한 시도를 찾지 못함 ({', '.join(unknown[:3])})"
        )
    out = plan_validation.Table(
        {s: {} for s in members}, t.indicator, t.unit, t.label, order=list(members)
    )
    out.meta["parent"] = members
    return out


class _Realign(Exception):
    """combine 의 두 쪽 최신 해가 달라 같은 해로 다시 계산해야 함."""

    def __init__(self, step: int, year: int, gets: set[int], latest: dict[str, int]):
        super().__init__(f"step {step}: {year}")
        self.step, self.year, self.gets, self.latest = step, year, gets, latest


def _year_of(period: str) -> int:
    """시점 이름의 해 ("2025" · "2026.10" · "2021~2025" 의 끝 해)."""
    digits = "".join(ch for ch in str(period).split("~")[-1].split("→")[-1] if ch.isdigit())
    return int(digits[:4]) if len(digits) >= 4 else 0


def _feeds(steps: list[dict], i: int) -> set[int]:
    """한 단계의 값에 들어간 get 단계의 번호를 모은다.

    지역만 고르는 regions와 pick의 기준은 뺀다.
    """
    s = steps[i]
    if s["op"] == "get":
        return {i}
    refs = [s[k] for k in ("of", "a", "b") if isinstance(s.get(k), int)]
    if s["op"] == "filter":
        base = next(iter((s.get("cond") or {}).values()), None)
        if isinstance(base, dict) and isinstance(base.get("from_step"), int):
            refs.append(base["from_step"])
    return set().union(*(_feeds(steps, r) for r in refs)) if refs else set()


def _asked_regions(
    steps: list[dict], i: int, asked: dict[int, list[str] | None]
) -> list[str] | None:
    """한 단계의 표에 있어야 할 지역 목록을 구한다.

    get이 지역을 정해 가져왔고 그 뒤로 지역을 줄이는 단계가 없을 때만 알 수 있다.

    Returns:
        지역 목록. 전체 지역("all")을 가져왔거나 중간에 줄었으면 None.
    """
    s = steps[i]
    if s["op"] == "get":
        return asked.get(i)
    if s["op"] == "change":
        return _asked_regions(steps, s["of"], asked)
    if s["op"] == "combine":
        a, b = (_asked_regions(steps, s[k], asked) for k in ("a", "b"))
        if a is None or b is None:
            return None
        return [r for r in a if r in b] or None
    return None


def _relative(years: list[str]) -> bool:
    return all(str(y).startswith("latest") for y in years)


def _pin_years(years: list[str], year: int) -> list[str]:
    """상대 시점("latest" · "latest-N" · "latest-2~latest")을 기준 해로 고정한다."""

    def one(e: str) -> str:
        e = e.strip()
        return str(year - (int(e.split("-", 1)[1]) if "-" in e else 0))

    return ["~".join(one(e) for e in str(y).split("~")) for y in years]


def _check_times(
    steps: list[dict], i: int, a: plan_validation.Table, b: plan_validation.Table, done: bool
) -> None:
    """최신 값끼리 견줄 때 두 쪽의 끝 해가 다르면 함께 있는 해로 다시 계산한다.

    질문이 연도를 정했거나 일부러 다른 시점을 고른 계획은 그대로 둔다.
    """
    if done:
        return
    ya, yb = _year_of(a.last_period()), _year_of(b.last_period())
    if not ya or not yb or ya == yb:
        return
    s = steps[i]
    ga, gb = _feeds(steps, s["a"]), _feeds(steps, s["b"])
    exprs_a = {tuple(steps[g]["years"]) for g in ga}
    exprs_b = {tuple(steps[g]["years"]) for g in gb}
    if not ga or not gb or exprs_a != exprs_b:
        return
    if not all(_relative(steps[g]["years"]) for g in ga | gb):
        return
    latest = {a.indicator or a.label or "앞 값": ya, b.indicator or b.label or "뒤 값": yb}
    raise _Realign(i, min(ya, yb), ga | gb, latest)


async def run(
    plan: dict,
    get: plan_validation.Getter,
    trace: dict | None = None,
    up: plan_validation.Up | None = None,
    *,
    strict_combine: bool = False,
) -> tuple[plan_validation.Table, list[plan_validation.Table]]:
    """계획의 단계를 순서대로 실행한다.

    combine의 두 쪽 최신 해가 다르면 한 번만, 두 자료가 함께 있는 가장 최근 해로 다시 계산한다. 그
    해로도 하지 못하면 처음 계산대로 두고 각 해를 밝힌다(meta의 aligned와 mixed).

    Returns:
        답 단계의 표와 모든 단계의 표.

    Raises:
        PlanError: 단계가 값을 내지 못한 경우. 단계 번호를 담는다.
    """
    try:
        return await _run(plan, get, trace, up=up, strict_combine=strict_combine)
    except _Realign as r:
        steps = [dict(x) for x in plan.get("steps") or []]
        for g in r.gets:
            steps[g]["years"] = _pin_years(list(steps[g]["years"]), r.year)
        aligned = {"step": r.step, "year": r.year, "latest": r.latest}
        try:
            return await _run(
                {**plan, "steps": steps},
                get,
                trace,
                aligned=aligned,
                up=up,
                strict_combine=strict_combine,
            )
        except plan_validation.PlanError:
            if strict_combine:
                raise
            return await _run(plan, get, trace, mixed={"step": r.step, "latest": r.latest}, up=up)


async def _run(
    plan: dict,
    get: plan_validation.Getter,
    trace: dict | None = None,
    aligned: dict | None = None,
    mixed: dict | None = None,
    up: plan_validation.Up | None = None,
    strict_combine: bool = False,
) -> tuple[plan_validation.Table, list[plan_validation.Table]]:
    steps = plan.get("steps") or []
    problems = plan_validation.validate(steps, len(plan.get("indicators") or []))
    if problems:
        raise plan_validation.PlanError("bad_plan", None, " · ".join(problems))
    results: list[plan_validation.Table] = []
    asked: dict[int, list[str] | None] = {}
    log: list[dict] = []
    if trace is not None:
        trace["plan_exec"] = log
        if aligned:
            trace["plan_exec_aligned"] = aligned
    for i, s in enumerate(steps):
        op = s["op"]
        try:
            if op == "get":
                regs = s.get("regions", "all")
                if isinstance(regs, dict):
                    regs = results[regs["from_step"]].regions()
                    if not regs:
                        raise plan_validation.PlanError(
                            "missing_data", i, "앞 step 이 남긴 지역이 없음"
                        )
                asked[i] = list(regs) if isinstance(regs, list) else None
                t = await get(
                    s["indicator"],
                    regs,
                    plan_validation.expand_years(list(s["years"])),
                    s.get("sex"),
                )
                if not t.rows:
                    raise plan_validation.PlanError("missing_data", i, "가져온 값이 없음")
            elif op == "change":
                t = plan_operations.change(
                    results[s["of"]], s["from"], s["to"], s.get("how", "diff")
                )
            elif op == "combine":
                a, b = results[s["a"]], results[s["b"]]
                _check_times(steps, i, a, b, bool(aligned or mixed))
                if strict_combine:
                    _compare_conditions(a, b, s)
                t = plan_operations.combine(
                    a, b, s["how"], float(s.get("scale") or 1), rhs_factor=s.get("rhs_factor")
                )
                if aligned and aligned["step"] == i:
                    t.meta["aligned"] = {"year": aligned["year"], "latest": aligned["latest"]}
                if mixed and mixed["step"] == i:
                    t.meta["mixed"] = mixed["latest"]
            elif op == "rank":
                t = plan_operations.rank(
                    results[s["of"]], s.get("top"), s.get("top_pct"), bool(s.get("ascending"))
                )
            elif op == "filter":
                base = next(iter(s["cond"].values()))
                ref = results[base["from_step"]] if isinstance(base, dict) else None
                t = plan_operations.filter_(results[s["of"]], s["cond"], bool(s.get("every")), ref)
            elif op == "aggregate":
                t = plan_operations.aggregate(
                    results[s["of"]],
                    s["how"],
                    s.get("over", "regions"),
                    _asked_regions(steps, s["of"], asked),
                )
            elif op == "parent":
                t = parent(results[s["of"]], up)
            else:
                t = plan_operations.pick(
                    results[s["of"]], results[s["regions"]["from_step"]].regions()
                )
        except plan_validation.PlanError as e:
            if e.step is None:
                e.step = i
            log.append({"step": i, "op": op, "status": e.code, "why": e.why})
            raise
        results.append(t)
        log.append(
            {
                "step": i,
                "op": op,
                "status": "ok",
                "regions": len(t.rows),
                "periods": t.periods()[:4],
            }
        )
    answer = plan.get("answer") or {}
    k = answer.get("step", len(results) - 1)
    if not (isinstance(k, int) and 0 <= k < len(results)):
        raise plan_validation.PlanError("bad_plan", None, f"answer.step {k!r} 가 없음")
    return results[k], results


def _compare_conditions(a: plan_validation.Table, b: plan_validation.Table, step: dict) -> None:
    how = step["how"]
    if a.periods() != b.periods():
        raise plan_validation.PlanError(
            "period_unsupported", None, "연산에 쓰인 자료의 기간이 다릅니다."
        )
    if (how != "ratio" or step.get("scale") == 100) and (not a.unit or a.unit != b.unit):
        raise plan_validation.PlanError(
            "unit_mismatch", None, "연산에 쓰인 자료의 단위가 일치하지 않습니다."
        )
    if how == "ratio" and all(v == 0 for row in b.rows.values() for v in row.values()):
        raise plan_validation.PlanError(
            "zero_denominator", None, "분모가 0이라 비율을 계산할 수 없습니다."
        )


_MOVED = {
    "PlanError": "app.services.calculation.plans.plan_validation",
    "Table": "app.services.calculation.plans.plan_validation",
    "aggregate": "app.services.calculation.plans.plan_operations",
    "combine": "app.services.calculation.plans.plan_operations",
    "expand_years": "app.services.calculation.plans.plan_validation",
    "filter_": "app.services.calculation.plans.plan_operations",
    "rank": "app.services.calculation.plans.plan_operations",
    "validate": "app.services.calculation.plans.plan_validation",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
