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

import math
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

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
    if len(steps) > MAX_STEPS:
        out.append(f"step 이 {len(steps)}개 (최대 {MAX_STEPS})")
    gets = 0
    for i, s in enumerate(steps):
        if not isinstance(s, dict):
            out.append(f"step {i}: 객체가 아님")
            continue
        op = s.get("op")
        if op not in OPS:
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
                    if len(expand_years(years)) > MAX_RANGE_YEARS:
                        out.append(f"step {i}: 구간은 {MAX_RANGE_YEARS}개 해까지")
                except ValueError as e:
                    out.append(f"step {i}: {e}")
        elif op == "change":
            if "of" not in s or not s.get("from") or not s.get("to"):
                out.append(f"step {i}: change 는 of · from · to 가 필요")
            if s.get("how", "diff") not in CHANGE_HOW:
                out.append(f"step {i}: change.how {s.get('how')!r}")
        elif op == "combine":
            if "a" not in s or "b" not in s:
                out.append(f"step {i}: combine 은 a · b 가 필요")
            if s.get("how") not in COMBINE_HOW:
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
            elif next(iter(cond)) not in FILTER_KEYS:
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
            if s.get("how") not in AGG_HOW:
                out.append(f"step {i}: aggregate.how {s.get('how')!r}")
            if s.get("over", "regions") not in AGG_OVER:
                out.append(f"step {i}: aggregate.over {s.get('over')!r}")
    if gets > MAX_GETS:
        out.append(f"get 이 {gets}개 (최대 {MAX_GETS})")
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


def _round(v: float | None) -> float | None:
    return None if v is None else round(v, 2)


def _change_value(a: float | None, b: float | None, how: str) -> float | None:
    if a is None or b is None:
        return None
    if how == "diff":
        return _round(b - a)
    if how == "rate":
        return None if a == 0 else _round((b - a) / a * 100)
    return None if a == 0 else _round(b / a)  # ratio


def change(t: Table, from_: str, to: str, how: str = "diff") -> Table:
    p0, p1 = _resolve_period(t, from_), _resolve_period(t, to)
    label = f"{p0}→{p1}"
    rows = {r: {label: _change_value(v.get(p0), v.get(p1), how)} for r, v in t.rows.items()}
    unit = {"diff": "%p" if t.unit == "%" else t.unit, "rate": "%", "ratio": "배"}[how]
    how_ko = {"diff": "변화", "rate": "증감률", "ratio": "배"}[how]
    # 두 시점은 결과의 시점(period)이 말한다: 이름에 또 넣으면 '2016년→2025년 인구 2016→2025 증감률'
    out = Table(rows, t.indicator, unit, f"{t.label or t.indicator or ''} {how_ko}".strip())
    # 답에 "41.36% → 45.83% (+4.47%p)"처럼 전 · 후 값을 같이 보이도록 남긴다
    out.meta["from_to"] = {r: (v.get(p0), v.get(p1)) for r, v in t.rows.items()}
    out.meta["from_to_unit"] = t.unit
    return out


def _combine_value(a: float | None, b: float | None, how: str, scale: float) -> float | None:
    if a is None or b is None:
        return None
    if how == "sum":
        return _round(a + b)
    if how == "ratio":
        return None if b == 0 else _round(a / b * scale)
    return _round(a - b)  # diff · which_larger


TOTAL_CELL = re.compile(r"(?:^|\s)(?:계|합계|총계|소계|전체)$")


def _total_and_part(a: Table, b: Table) -> tuple[Table, dict[str, str]] | None:
    """더하려는 두 값이 같은 항목 칸을 두고 한 분류만 다르고 한쪽이 그 분류의 계 칸이면 (계 쪽 표,
    무엇을 뺐는지). 계에 다른 쪽이 이미 들어 있다 ('국제결혼이주자, 성별 계' + '국제결혼이주자, 성별
    자녀' → '성별 계'만). 같은 조사의 판이 달라 표 ID가 달라도 칸 구성이 같으면 같다"""
    ca, cb = a.meta.get("cells") or {}, b.meta.get("cells") or {}
    if not ca.get("cells") or not cb.get("cells"):
        return None
    sa = {s.strip() for s in str(ca.get("cells") or "").split(",") if s.strip()}
    sb = {s.strip() for s in str(cb.get("cells") or "").split(",") if s.strip()}
    only_a, only_b = sa - sb, sb - sa
    if not sa & sb or len(only_a) != 1 or len(only_b) != 1:
        return None
    x, y = only_a.pop(), only_b.pop()
    dim_x, _, val_x = x.rpartition(" ")
    dim_y, _, val_y = y.rpartition(" ")
    if not dim_x or dim_x != dim_y:
        return None
    if TOTAL_CELL.search(x) and not TOTAL_CELL.search(y):
        return a, {"dim": dim_x, "total": val_x, "part": val_y}
    if TOTAL_CELL.search(y) and not TOTAL_CELL.search(x):
        return b, {"dim": dim_y, "total": val_y, "part": val_x}
    return None


def combine(
    a: Table, b: Table, how: str, scale: float = 1.0, *, rhs_factor: float | None = None
) -> Table:
    """같은 지역 · 같은 시점끼리. 한쪽이 시점 하나뿐이면 그 값을 모든 시점에 쓴다.
    두 결과가 모두 값 하나(모은 값 · 순위 1곳)이고 지역이 다르면 그 두 값끼리"""
    if how == "sum" and (found := _total_and_part(a, b)) is not None:
        whole, kept = found
        rows = {r: dict(v) for r, v in whole.rows.items()}
        out = Table(rows, whole.indicator, whole.unit, whole.label, order=whole.order)
        out.meta = {**whole.meta, "total_only": kept}
        return out
    regions = [r for r in a.regions() if r in b.rows]
    if not regions and len(a.rows) == 1 and len(b.rows) == 1:
        return _combine_scalars(a, b, how, scale)
    if not regions:
        raise PlanError("missing_data", None, "두 결과에 겹치는 지역이 없음")
    rows: dict[str, dict[str, float | None]] = {}
    larger: dict[str, str] = {}
    for r in regions:
        ra, rb = a.rows[r], b.rows[r]
        periods = [p for p in ra if p in rb] or (
            list(ra) if len(rb) == 1 else list(rb) if len(ra) == 1 else []
        )
        row: dict[str, float | None] = {}
        for p in periods:
            va = ra.get(p, next(iter(ra.values())) if len(ra) == 1 else None)
            vb = rb.get(p, next(iter(rb.values())) if len(rb) == 1 else None)
            if rhs_factor is not None and va is not None and vb is not None:
                # 십진수 배수의 경계에서 110 < 1.1 × 100 처럼 틀리지 않게 한다.
                row[p] = float(Decimal(str(va)) - Decimal(str(rhs_factor)) * Decimal(str(vb)))
            else:
                row[p] = _combine_value(va, vb, how, scale)
            if how == "which_larger" and va is not None and vb is not None:
                larger[r] = "a" if va > vb else "b" if vb > va else "같음"
        rows[r] = row
    if not any(v is not None for row in rows.values() for v in row.values()):
        raise PlanError("missing_data", None, "두 결과에 겹치는 시점이 없음")
    unit = {
        "sum": a.unit,
        "diff": "%p" if a.unit == b.unit == "%" else a.unit,
        "which_larger": a.unit,
        "ratio": "%" if scale == 100 else "배",
    }
    how_ko = {"sum": "합", "diff": "차이", "ratio": "비율", "which_larger": "비교"}[how]
    out = Table(rows, None, unit[how], f"{a.label or ''} − {b.label or ''} {how_ko}".strip())
    if how in ("sum", "ratio"):
        out.label = (
            f"{a.label or ''} {'+' if how == 'sum' else '÷'} {b.label or ''} {how_ko}".strip()
        )
    if rhs_factor is not None:
        left, right = a.label or a.indicator or "", b.label or b.indicator or ""
        out.label = f"{left} − ({right} × {rhs_factor:g})"
    if larger:
        out.meta["larger"] = larger
    return out


def _combine_scalars(a: Table, b: Table, how: str, scale: float) -> Table:
    """'상위 3곳 평균'과 '최하위 세종'처럼 지역이 다른 값 하나끼리"""
    (ra, va), (rb, vb) = (next(iter(t.rows.items())) for t in (a, b))
    pa, pb = (sorted(row, key=_period_key)[-1] for row in (va, vb))
    x, y = va[pa], vb[pb]
    sign = {"sum": "+", "ratio": "÷"}.get(how, "−")
    how_ko = {"sum": "합", "diff": "차이", "ratio": "비율", "which_larger": "비교"}[how]
    key = f"{ra} {sign} {rb}"
    unit = ("%" if scale == 100 else "배") if how == "ratio" else a.unit
    if how == "diff" and a.unit == b.unit == "%":
        unit = "%p"  # 비율끼리의 차이는 %p (combine 과 같게)
    label = f"{a.indicator or a.label or ''} {how_ko}".strip()
    out = Table({key: {pa: _combine_value(x, y, how, scale)}}, None, unit, label)
    out.meta["scalar"] = {"a": (ra, x), "b": (rb, y), "unit": a.unit, "how": how}
    if how == "which_larger" and x is not None and y is not None:
        out.meta["larger"] = {key: "a" if x > y else "b" if y > x else "같음"}
    return out


def _agg(how: str, xs: list[float]) -> float:
    if how == "mean":
        return sum(xs) / len(xs)
    return {"sum": sum, "max": max, "min": min}[how](xs)


def aggregate(t: Table, how: str, over: str = "regions", asked: list[str] | None = None) -> Table:
    """값 여럿을 하나로. regions: 지역들(전국 빼고)의 값을 하나로 → 행 하나.
    years: 지역마다 시점들을 하나로 → 시점 이름 '첫해~끝해' (한 해라도 비면 그 지역은 값 없음).
    asked: 모으려고 가져온 지역이 정해져 있을 때(이름을 댄 지역 · 앞 step 이 고른 지역) 그 목록.
    그중 하나라도 값이 없으면 모으지 않는다 ('서울 · 부산 합'에 서울 값만 내지 않는다).
    전체 지역("all")을 모을 때는 값이 없는 지역을 빼고 모으되 뺀 지역을 meta 에 남긴다"""
    if over == "years":
        ps = t.periods()
        if len(ps) < 2:
            raise PlanError("missing_data", None, "모을 시점이 하나뿐")
        span = f"{ps[0]}~{ps[-1]}"
        rows = {}
        for r, row in t.rows.items():
            xs = [v for p in ps if (v := row.get(p)) is not None]
            rows[r] = {span: _round(_agg(how, xs)) if len(xs) == len(ps) else None}
        label = f"{t.label or t.indicator or ''} {AGG_KO[how]}".strip()  # 기간은 시점 이름에
        out = Table(rows, t.indicator, t.unit, label, order=t.order)
        out.meta["agg"] = {"how": how, "over": over, "periods": ps}
        return out
    members = [r for r in t.regions() if r != NATION and t.single(r) is not None]
    if not members:
        raise PlanError("missing_data", None, "모을 값이 없음")
    if asked is not None:
        absent = [r for r in asked if r != NATION and r not in members]
        if absent:
            raise PlanError(
                "missing_data", None, f"{'·'.join(absent)} 자료가 없어 {AGG_KO[how]}을 낼 수 없음"
            )
    skipped = [r for r in t.regions() if r != NATION and r not in members]
    # 가져올 때부터 값이 없어 줄이 없는 지역 (get 이 남긴 것)
    skipped += [r for r in t.meta.get("no_data") or [] if r not in t.rows and r not in skipped]
    if len(members) == 1 and len(t.rows) == 1 and not skipped:
        # 지역이 하나면 모을 것이 없다: 그 값 · 이름 · 칸 기록 그대로 ('경상남도 합의 …'처럼 이름에
        # '합'이 붙지 않게). 모은 기록은 남긴다
        out = Table(dict(t.rows), t.indicator, t.unit, t.label, order=t.order)
        out.meta = {**t.meta, "agg": {"how": how, "over": over, "members": members, "single": True}}
        return out
    # 셋까지는 이름을, 그보다 많으면 개수만 ('17곳 평균'): 이름이 길어 문장이 읽히지 않는다
    shown = "·".join(members) if len(members) <= 3 else f"{len(members)}곳"
    key = f"{shown} {AGG_KO[how]}"
    value = _round(_agg(how, [t.single(r) for r in members]))
    label = f"{t.label or t.indicator or ''} {AGG_KO[how]}".strip()
    out = Table({key: {t.last_period(): value}}, t.indicator, t.unit, label)
    out.meta["agg"] = {"how": how, "over": over, "members": members}
    if skipped:
        out.meta["agg"]["skipped"] = skipped
    return out


def rank(
    t: Table, top: int | None = None, top_pct: float | None = None, ascending: bool = False
) -> Table:
    scored = [(r, t.single(r)) for r in t.regions() if r != NATION and t.single(r) is not None]
    if not scored:
        raise PlanError("missing_data", None, "순위를 매길 값이 없음")
    scored.sort(key=lambda x: (x[1], x[0]), reverse=not ascending)
    n = top if top is not None else max(1, math.ceil(len(scored) * float(top_pct) / 100))
    chosen = scored[:n]
    # 끝자리와 값이 같은 지역은 공동 순위로 함께 남긴다 (남녀 격차 2.71세 두 곳 중 하나만 내지 않게)
    chosen += [x for x in scored[n:] if x[1] == chosen[-1][1]]
    rows = {r: {t.last_period(): v} for r, v in chosen}
    out = Table(rows, t.indicator, t.unit, t.label, order=[r for r, _ in chosen])
    out.meta["total_regions"] = len(scored)
    out.meta["ascending"] = ascending
    return out


def _test(key: str, x: float):
    return {
        "ge": lambda v: v >= x,
        "gt": lambda v: v > x,
        "le": lambda v: v <= x,
        "lt": lambda v: v < x,
    }[key]


def filter_(
    t: Table, cond: dict[str, Any], every: bool = False, base_table: Table | None = None
) -> Table:
    """every: 모든 시점이 조건을 만족하는 지역만 (매년). base_table: above · below 의 기준이
    앞 step 의 값 하나일 때 (지역 평균 등)"""
    key, arg = next(iter(cond.items()))
    values = {r: t.single(r) for r in t.regions() if t.single(r) is not None}
    if every and key in ("ge", "gt", "le", "lt"):
        test = _test(key, float(arg))
        keep = [
            r
            for r, row in t.rows.items()
            if r != NATION and row and all(v is not None and test(v) for v in row.values())
        ]
        out = Table({r: dict(t.rows[r]) for r in keep}, t.indicator, t.unit, t.label, order=keep)
        out.meta.update(
            cond=cond,
            every=True,
            period=t.periods()[-1] if t.periods() else None,
            total_regions=len([r for r in t.rows if r != NATION]),
        )
        return out
    if key in ("above", "below"):
        if base_table is not None:
            if len(base_table.rows) != 1:
                raise PlanError("bad_plan", None, "비교 기준 step 은 값 하나여야 함")
            base_region, row = next(iter(base_table.rows.items()))
            base = row[sorted(row, key=_period_key)[-1]] if row else None
        else:
            base_region = arg if isinstance(arg, str) else NATION
            base = t.single(base_region)
        if base is None:
            raise PlanError("missing_data", None, f"비교 기준 {base_region} 의 값이 없음")
        keep = [
            r
            for r, v in values.items()
            if r not in (base_region, NATION) and (v > base if key == "above" else v < base)
        ]
    elif key in ("top_pct", "bottom_pct"):
        ranked = sorted(
            (r for r in values if r != NATION), key=lambda r: values[r], reverse=key == "top_pct"
        )
        n = max(1, math.ceil(len(ranked) * float(arg) / 100))
        keep = ranked[:n]
    else:
        test = _test(key, float(arg))
        keep = [r for r, v in values.items() if r != NATION and test(v)]
    rows = {r: dict(t.rows[r]) for r in keep}
    out = Table(rows, t.indicator, t.unit, t.label, order=keep)
    out.meta["cond"] = cond
    if key in ("above", "below"):
        out.meta["base"] = (base_region, base)  # 기준 지역과 그 값 ('전국(20.3%)보다 높은')
    out.meta["period"] = t.periods()[-1] if t.periods() else None  # 0곳이어도 시점은 남긴다
    out.meta["total_regions"] = len([r for r in values if r != NATION])
    return out


def pick(t: Table, regions: list[str]) -> Table:
    rows = {r: dict(t.rows[r]) for r in regions if r in t.rows}
    if not rows:
        raise PlanError("missing_data", None, "앞 step 이 남긴 지역이 이 표에 없음")
    return Table(rows, t.indicator, t.unit, t.label, order=[r for r in regions if r in rows])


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


def describe_step(s: dict, t: Table) -> str:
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


def describe_steps(steps: list[dict], results: list[Table]) -> str:
    return " → ".join(
        f"{i + 1}. {describe_step(s, t)}"
        for i, (s, t) in enumerate(zip(steps, results, strict=False))
    )


def parent(t: Table, up: Up | None) -> Table:
    """지역들을 속한 시도로 (순서는 처음 나온 순, 겹치면 한 번). meta parent = {시도: [시군구 …]}"""
    if up is None:
        raise PlanError("bad_plan", None, "상위 지역을 찾을 수 없음 (up 없음)")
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
        raise PlanError("missing_data", None, f"속한 시도를 찾지 못함 ({', '.join(unknown[:3])})")
    out = Table({s: {} for s in members}, t.indicator, t.unit, t.label, order=list(members))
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


def _check_times(steps: list[dict], i: int, a: Table, b: Table, done: bool) -> None:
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
    plan: dict, get: Getter, trace: dict | None = None, up: Up | None = None
) -> tuple[Table, list[Table]]:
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
        except PlanError:
            return await _run(plan, get, trace, mixed={"step": r.step, "latest": r.latest}, up=up)


async def _run(
    plan: dict,
    get: Getter,
    trace: dict | None = None,
    aligned: dict | None = None,
    mixed: dict | None = None,
    up: Up | None = None,
) -> tuple[Table, list[Table]]:
    steps = plan.get("steps") or []
    problems = validate(steps, len(plan.get("indicators") or []))
    if problems:
        raise PlanError("bad_plan", None, " · ".join(problems))
    results: list[Table] = []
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
                        raise PlanError("missing_data", i, "앞 step 이 남긴 지역이 없음")
                asked[i] = list(regs) if isinstance(regs, list) else None
                t = await get(s["indicator"], regs, expand_years(list(s["years"])), s.get("sex"))
                if not t.rows:
                    raise PlanError("missing_data", i, "가져온 값이 없음")
            elif op == "change":
                t = change(results[s["of"]], s["from"], s["to"], s.get("how", "diff"))
            elif op == "combine":
                a, b = results[s["a"]], results[s["b"]]
                _check_times(steps, i, a, b, bool(aligned or mixed))
                t = combine(
                    a, b, s["how"], float(s.get("scale") or 1), rhs_factor=s.get("rhs_factor")
                )
                if aligned and aligned["step"] == i:
                    t.meta["aligned"] = {"year": aligned["year"], "latest": aligned["latest"]}
                if mixed and mixed["step"] == i:
                    t.meta["mixed"] = mixed["latest"]
            elif op == "rank":
                t = rank(results[s["of"]], s.get("top"), s.get("top_pct"), bool(s.get("ascending")))
            elif op == "filter":
                base = next(iter(s["cond"].values()))
                ref = results[base["from_step"]] if isinstance(base, dict) else None
                t = filter_(results[s["of"]], s["cond"], bool(s.get("every")), ref)
            elif op == "aggregate":
                t = aggregate(
                    results[s["of"]],
                    s["how"],
                    s.get("over", "regions"),
                    _asked_regions(steps, s["of"], asked),
                )
            elif op == "parent":
                t = parent(results[s["of"]], up)
            else:
                t = pick(results[s["of"]], results[s["regions"]["from_step"]].regions())
        except PlanError as e:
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
        raise PlanError("bad_plan", None, f"answer.step {k!r} 가 없음")
    return results[k], results
