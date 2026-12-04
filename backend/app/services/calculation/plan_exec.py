"""복합 질문의 계산 계획 실행기.

계획은 연산(step)의 순서다. 모든 step의 결과는 같은 모양 — 지역 × 시점 표(Table) — 라 서로 이어진다.
LLM은 계획만 적고 숫자는 여기(코드)가 낸다. 값을 가져오는 get 은 바깥에서 받는다(사전 · 표 경로).

연산(닫힌 목록 8개)
- get     : indicator · regions · years · (sex) → 표              (바깥의 getter 가 가져옴)
- change  : 두 시점의 변화 (diff · rate · ratio)                   → 지역 × 1
- combine : 두 step 을 같은 지역 · 시점끼리 (diff · ratio · sum · which_larger)
- rank    : 상위 N (top 또는 top_pct, ascending)                  → 지역 × 1 (순서 있음)
- filter  : 조건을 만족하는 지역만 (ge · gt · le · lt · above · below · top_pct · bottom_pct).
            every=true 면 모든 시점이 조건을 만족해야 한다 (매년). above · below 의 기준은
            지역 이름 또는 {"from_step": k} (그 step 의 값 하나, 예: 지역 평균)
- pick    : 앞 step 이 남긴 지역만
- aggregate: 값 여럿을 하나로 (mean · sum · max · min). over="regions" 면 지역들을 하나로
            (상위 3곳 평균), over="years" 면 지역마다 시점들을 하나로 (5년 합)
- parent  : 앞 step 이 남긴 시군구를 그 시군구가 속한 시도로 (겹치면 한 번). 값은 없고 지역 목록만
            남는다 → 다음 get 이 regions {"from_step": k} 로 그 시도들의 값을 가져온다
            ("그 시군구들이 속한 시도의 …"). 시도 이름은 바깥(up)이 알려 준다

regions 는 "all" · 지역 이름 목록 · {"from_step": k} 셋 중 하나. years 는 숫자 연도 문자열 또는
"latest" · "latest-N" 상대 표현, 또는 구간 "latest-4~latest" · "2016~2020" (그 사이 모든 해).
실제 연도는 getter(자료 범위)가 정한다.

값 하나인 두 결과(모은 값 · 순위 1곳)는 지역이 달라도 combine 한다 ('3곳 평균 − 세종')."""

from __future__ import annotations

from importlib import import_module

from app.services.calculation.plans import plan_operations, plan_validation
from app.services.language.josa import josa

OPS = ("get", "change", "combine", "rank", "filter", "pick", "aggregate", "parent")


CHANGE_HOW = ("diff", "rate", "ratio")


COMBINE_HOW = ("diff", "ratio", "sum", "which_larger")


FILTER_KEYS = ("ge", "gt", "le", "lt", "above", "below", "top_pct", "bottom_pct")


AGG_HOW = ("mean", "sum", "max", "min")


AGG_OVER = ("regions", "years")


AGG_KO = {"mean": "평균", "sum": "합", "max": "최댓값", "min": "최솟값"}


MAX_RANGE_YEARS = 11  # 구간 시점 "latest-10~latest" 까지


MAX_STEPS = 8  # 걸러내기 둘 + 변화 둘 + 합 + 순위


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
    """실행한 step 하나를 그 결과 표로 적는다. 계획이 적은 설명(why)이 아니라 코드가 실제로 한
    일이라야 판정과 답이 계산을 바로 읽는다 (두 시점 값의 증감률을 '증가율의 변화'로 적지 않게)"""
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
    """지역들을 속한 시도로 (순서는 처음 나온 순, 겹치면 한 번). meta parent = {시도: [시군구 …]}"""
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


# ---------------------------------------------------------------- 실행
# ---------------------------------------------------------------- 시점 맞추기
class _Realign(Exception):
    """combine 의 두 쪽 최신 해가 달라 같은 해로 다시 계산해야 함"""

    def __init__(self, step: int, year: int, gets: set[int], latest: dict[str, int]):
        super().__init__(f"step {step}: {year}")
        self.step, self.year, self.gets, self.latest = step, year, gets, latest


def _year_of(period: str) -> int:
    """시점 이름의 해 ("2025" · "2026.10" · "2021~2025" 의 끝 해)"""
    digits = "".join(ch for ch in str(period).split("~")[-1].split("→")[-1] if ch.isdigit())
    return int(digits[:4]) if len(digits) >= 4 else 0


def _feeds(steps: list[dict], i: int) -> set[int]:
    """step i 의 값에 들어간 get step 번호들 (지역만 고르는 regions · pick 기준은 빼고)"""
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
    """step i 의 표에 있어야 할 지역 목록. get 이 지역을 정해 가져왔고(이름 목록 · 앞 step 이
    고른 지역) 그 뒤로 지역을 줄이는 step(순위 · 걸러내기 · 고르기)이 없을 때만 안다.
    전체 지역("all")을 가져왔거나 중간에 지역이 줄었으면 None"""
    s = steps[i]
    if s["op"] == "get":
        return asked.get(i)
    if s["op"] == "change":
        return _asked_regions(steps, s["of"], asked)
    if s["op"] == "combine":
        a, b = (_asked_regions(steps, s[k], asked) for k in ("a", "b"))
        if a is None or b is None:
            return None
        # combine 은 두 쪽에 다 있는 지역만 남긴다: 있어야 할 지역도 그 공통 지역이다. 한쪽 목록을
        # 그대로 쓰면 다른 쪽에 없는 지역을 '자료 없음'으로 보고 공통 지역의 값까지 못 낸다
        return [r for r in a if r in b] or None
    return None


def _relative(years: list[str]) -> bool:
    return all(str(y).startswith("latest") for y in years)


def _pin_years(years: list[str], year: int) -> list[str]:
    """상대 시점("latest" · "latest-N" · "latest-2~latest")을 기준 해로 고정한다"""

    def one(e: str) -> str:
        e = e.strip()
        return str(year - (int(e.split("-", 1)[1]) if "-" in e else 0))

    return ["~".join(one(e) for e in str(y).split("~")) for y in years]


def _check_times(
    steps: list[dict], i: int, a: plan_validation.Table, b: plan_validation.Table, done: bool
) -> None:
    """같은 '최신'을 물은 두 쪽의 끝 해가 다르면(출생아 2025 · 1인 가구 2020) 함께 있는 해로
    다시 계산한다. 질문이 연도를 정했거나 일부러 다른 시점(latest · latest-5)이면 그대로"""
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
) -> tuple[plan_validation.Table, list[plan_validation.Table]]:
    """steps 를 순서대로. (답 step 의 표, 모든 step 의 표). 실패하면 PlanError(step 번호 포함).
    combine 의 두 쪽 최신 해가 다르면 한 번만, 두 자료가 함께 있는 가장 최근 해로 다시 계산한다.
    그 해로도 못 하면 처음 계산대로 두고 각 해를 밝힌다 (meta aligned · mixed)"""
    try:
        return await _run(plan, get, trace, up=up)
    except _Realign as r:
        steps = [dict(x) for x in plan.get("steps") or []]
        for g in r.gets:
            steps[g]["years"] = _pin_years(list(steps[g]["years"]), r.year)
        aligned = {"step": r.step, "year": r.year, "latest": r.latest}
        try:
            return await _run({**plan, "steps": steps}, get, trace, aligned=aligned, up=up)
        except plan_validation.PlanError:
            return await _run(plan, get, trace, mixed={"step": r.step, "latest": r.latest}, up=up)


async def _run(
    plan: dict,
    get: plan_validation.Getter,
    trace: dict | None = None,
    aligned: dict | None = None,
    mixed: dict | None = None,
    up: plan_validation.Up | None = None,
) -> tuple[plan_validation.Table, list[plan_validation.Table]]:
    steps = plan.get("steps") or []
    problems = plan_validation.validate(steps, len(plan.get("indicators") or []))
    if problems:
        raise plan_validation.PlanError("bad_plan", None, " · ".join(problems))
    results: list[plan_validation.Table] = []
    asked: dict[int, list[str] | None] = {}  # get step → 정해서 가져온 지역 목록 (전체면 None)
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
