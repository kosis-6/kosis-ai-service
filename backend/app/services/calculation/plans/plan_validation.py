"""계산 계획의 단계, 입력과 조회 시점을 검증한다."""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.services.calculation import plan_exec


class PlanError(Exception):
    """계획이 틀렸거나(검증) 어느 step 이 값을 못 냈다(실행). code 는 상태 이름, step 은 번호"""

    def __init__(self, code: str, step: int | None, why: str) -> None:
        super().__init__(why)
        self.code, self.step, self.why = code, step, why


@dataclass
class Table:
    """지역 × 시점 표. rows[지역][시점] = 값(없으면 None). order 는 순위 step 이 남긴 지역 순서"""

    rows: dict[str, dict[str, float | None]]
    indicator: str | None = None
    unit: str | None = None
    label: str | None = None
    order: list[str] | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def regions(self) -> list[str]:
        return self.order if self.order is not None else list(self.rows)

    def periods(self) -> list[str]:
        seen: dict[str, None] = {}
        for r in self.rows.values():
            for p in r:
                seen.setdefault(p, None)
        return sorted(seen, key=_period_key)

    def last_period(self) -> str:
        ps = self.periods()
        if not ps:
            raise PlanError("missing_data", None, "값이 없는 표")
        return ps[-1]

    def single(self, region: str) -> float | None:
        """지역의 값 하나 (시점이 여럿이면 마지막 시점)"""
        row = self.rows.get(region) or {}
        if not row:
            return None
        return row[sorted(row, key=_period_key)[-1]]


# (indicator, regions, years, sex) → 표. sex 는 get step 이 남 · 여를 따로 가져올 때만 (없으면 None)
Getter = Callable[[int, Any, list[str], str | None], Awaitable[Table]]


# get(indicator 번호, regions 지정, years 표현 목록) → Table.
# regions 지정은 "all" 또는 지역 이름 목록
# 지역 이름 → 그 지역이 속한 시도 이름 (시도면 그대로, 모르면 None). parent 연산이 쓴다
Up = Callable[[str], str | None]


def _period_key(p: str) -> tuple:
    digits = "".join(ch for ch in str(p) if ch.isdigit())
    return (int(digits) if digits else 0, str(p))


# ---------------------------------------------------------------- 검증 (실행 전, LLM 없이)
def validate(steps: list[dict], n_indicators: int) -> list[str]:
    """틀린 점 목록. 비어 있으면 실행해도 된다"""
    out: list[str] = []
    if not isinstance(steps, list) or not steps:
        return ["steps 가 비어 있음"]
    if len(steps) > plan_exec.MAX_STEPS:
        out.append(f"step 이 {len(steps)}개 (최대 {plan_exec.MAX_STEPS})")
    gets = 0
    for i, s in enumerate(steps):
        if not isinstance(s, dict):
            out.append(f"step {i}: 객체가 아님")
            continue
        op = s.get("op")
        if op not in plan_exec.OPS:
            out.append(f"step {i}: 모르는 연산 {op!r}")
            continue
        for key in ("of", "a", "b"):
            if key in s and not (isinstance(s[key], int) and 0 <= s[key] < i):
                out.append(f"step {i}: {key} 는 앞 step 번호여야 함 ({s[key]!r})")
        if op == "get":
            gets += 1
            ind = s.get("indicator")
            if not (isinstance(ind, int) and 0 <= ind < n_indicators):
                out.append(f"step {i}: indicator 번호 {ind!r} 가 없음")
            regs = s.get("regions", "all")
            if isinstance(regs, dict):
                k = regs.get("from_step")
                if not (isinstance(k, int) and 0 <= k < i):
                    out.append(f"step {i}: regions.from_step 은 앞 step 번호여야 함")
            elif regs != "all" and not (
                isinstance(regs, list) and all(isinstance(r, str) for r in regs)
            ):
                out.append(f"step {i}: regions 는 'all' · 이름 목록 · from_step 중 하나")
            years = s.get("years") or []
            if not (isinstance(years, list) and years and all(isinstance(y, str) for y in years)):
                out.append(f"step {i}: years 가 비어 있음")
            elif len(years) > 2:
                out.append(f"step {i}: years 는 최대 둘 (한 시점 · 두 시점 · 구간 하나)")
            else:
                try:
                    if len(expand_years(years)) > plan_exec.MAX_RANGE_YEARS:
                        out.append(f"step {i}: 구간은 {plan_exec.MAX_RANGE_YEARS}개 해까지")
                except ValueError as e:
                    out.append(f"step {i}: {e}")
        elif op == "change":
            if "of" not in s or not s.get("from") or not s.get("to"):
                out.append(f"step {i}: change 는 of · from · to 가 필요")
            if s.get("how", "diff") not in plan_exec.CHANGE_HOW:
                out.append(f"step {i}: change.how {s.get('how')!r}")
        elif op == "combine":
            if "a" not in s or "b" not in s:
                out.append(f"step {i}: combine 은 a · b 가 필요")
            if s.get("how") not in plan_exec.COMBINE_HOW:
                out.append(f"step {i}: combine.how {s.get('how')!r}")
            if "rhs_factor" in s and not (
                s.get("how") == "diff"
                and isinstance(s["rhs_factor"], (int, float))
                and math.isfinite(s["rhs_factor"])
                and s["rhs_factor"] >= 0
            ):
                out.append(f"step {i}: rhs_factor 는 차이에 쓰는 유한한 배수")
        elif op == "rank":
            if "of" not in s:
                out.append(f"step {i}: rank 는 of 가 필요")
            top, pct = s.get("top"), s.get("top_pct")
            if top is None and pct is None:
                out.append(f"step {i}: rank 는 top 또는 top_pct 가 필요")
            if top is not None and not (isinstance(top, int) and 1 <= top <= 50):
                out.append(f"step {i}: top 은 1~50")
        elif op == "filter":
            cond = s.get("cond")
            if "of" not in s or not isinstance(cond, dict) or len(cond) != 1:
                out.append(f"step {i}: filter 는 of 와 cond 하나가 필요")
            elif next(iter(cond)) not in plan_exec.FILTER_KEYS:
                out.append(f"step {i}: filter.cond {next(iter(cond))!r}")
            else:
                key, val = next(iter(cond.items()))
                if isinstance(val, dict):
                    k = val.get("from_step")
                    if key not in ("above", "below") or not (isinstance(k, int) and 0 <= k < i):
                        out.append(f"step {i}: 기준 from_step 은 above · below 에 앞 step 번호로")
        elif op == "pick":
            regs = s.get("regions")
            if "of" not in s or not isinstance(regs, dict) or "from_step" not in regs:
                out.append(f"step {i}: pick 은 of 와 regions.from_step 이 필요")
        elif op == "parent":
            if "of" not in s:
                out.append(f"step {i}: parent 는 of 가 필요")
        elif op == "aggregate":
            if "of" not in s:
                out.append(f"step {i}: aggregate 는 of 가 필요")
            if s.get("how") not in plan_exec.AGG_HOW:
                out.append(f"step {i}: aggregate.how {s.get('how')!r}")
            if s.get("over", "regions") not in plan_exec.AGG_OVER:
                out.append(f"step {i}: aggregate.over {s.get('over')!r}")
    if gets > plan_exec.MAX_GETS:
        out.append(f"get 이 {gets}개 (최대 {plan_exec.MAX_GETS})")
    if gets == 0:
        out.append("get 이 없음")
    return out


def expand_years(years: list[str]) -> list[str]:
    """구간 "latest-4~latest" · "2016~2020" 을 그 사이 해 목록으로. 구간이 아니면 그대로"""
    out: list[str] = []
    for y in years:
        if "~" not in str(y):
            out.append(str(y))
            continue
        a, b = (x.strip() for x in str(y).split("~", 1))
        if a.startswith("latest") and b.startswith("latest"):
            na = int(a.split("-", 1)[1]) if "-" in a else 0
            nb = int(b.split("-", 1)[1]) if "-" in b else 0
            if na < nb:
                raise ValueError(f"구간 {y} 의 순서가 거꾸로")
            out += [f"latest-{n}" if n else "latest" for n in range(na, nb - 1, -1)]
        elif a.isdigit() and b.isdigit():
            if int(a) > int(b):
                raise ValueError(f"구간 {y} 의 순서가 거꾸로")
            out += [str(n) for n in range(int(a), int(b) + 1)]
        else:
            raise ValueError(f"구간 {y} 는 latest-N~latest 또는 연도~연도")
    return out


# ---------------------------------------------------------------- 연산
def _resolve_period(t: Table, expr: str) -> str:
    """'latest' · 'latest-N' · '2019' 를 표의 시점 이름으로"""
    ps = t.periods()
    if not ps:
        raise PlanError("missing_data", None, "값이 없는 표")
    e = str(expr).strip()
    if e == "latest":
        return ps[-1]
    if e.startswith("latest-"):
        n = int(e.split("-", 1)[1])
        base = _period_key(ps[-1])[0] - n
        for p in ps:
            if _period_key(p)[0] == base:
                return p
        raise PlanError(
            "out_of_range", None, f"{e} 에 해당하는 시점이 표에 없음 ({ps[0]}~{ps[-1]})"
        )
    if e in ps:
        return e
    for p in ps:
        if _period_key(p)[0] == _period_key(e)[0]:
            return p
    raise PlanError("out_of_range", None, f"시점 {e} 가 표에 없음 ({ps[0]}~{ps[-1]})")
