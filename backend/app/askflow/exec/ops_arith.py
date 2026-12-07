"""산술 연산: 더하기 · 빼기 · 곱하기 · 나누기 · 비율 · 차이 · 배수 · scale ·
증감 · 증감률 · %p · 연평균.

함수 모양: fn(inputs: list[Frame], args: dict) -> Frame.
args 의 from · to 는 run 이 실제 시점(int)으로 바꿔 넘긴다.
증감 · 증감률은 항상 '나중 − 이전'(결정 C3).
"""

import math

from app.askflow.exec import units
from app.askflow.exec.align import binary
from app.askflow.exec.frame import Frame, Key


def _div(x: float, y: float) -> float | None:
    return None if y == 0 else x / y


def add(ins: list[Frame], args: dict) -> Frame:
    out = ins[0]
    for f in ins[1:]:
        out = binary(out, f, lambda x, y: x + y)
    if all(len(f.cells) == 1 for f in ins):
        # 값 하나씩을 더하면 결과 칸 이름이 첫 값의 것(예: '강남구')으로 남아 합이 한 곳의 값처럼
        # 읽힌다 (12/06 점검: 답 쓰기 · 자기 점검이 '서울 값만 나왔다'로 오해)
        # → 더한 이름을 모두 적는다
        keys = [next(iter(f.cells)) for f in ins]
        merged = Key(
            *(" + ".join(dict.fromkeys(str(getattr(k, d)) for k in keys if getattr(k, d)))
              if len({getattr(k, d) for k in keys}) > 1 else getattr(keys[0], d)
              for d in ("region", "period", "label"))
        )  # fmt: skip
        if merged.period and not isinstance(merged.period, int):  # 시점이 다르면 그대로 둔다
            merged = Key(merged.region, keys[0].period, merged.label)
        (v,) = out.cells.values()
        out = out.derive({merged: v}, digits=out.digits, roles=out.roles)
    return out


def subtract(ins, args):
    return binary(ins[0], ins[1], lambda x, y: x - y)


def diff(ins, args):
    a = ins[0]
    return binary(a, ins[1], lambda x, y: x - y, unit=units.diff_unit(a.kind, a.unit))


def multiply(ins, args):
    return binary(ins[0], ins[1], lambda x, y: x * y, kind="number", unit="")


def divide(ins, args):
    return binary(ins[0], ins[1], _div, kind="number", unit="")


def _period_clash(a: Frame, b: Frame) -> str | None:
    """분자 · 분모가 각각 시점 하나인데 그 시점이 다르면 이유 (12/07 세진: 2025년 65세 이상 ÷
    2010년 총인구로 비율을 내던 것). 정해진 계산 규칙 — 같은 시점끼리만 비율을 낸다"""
    pa = {k.period for k in a.cells if k.period}
    pb = {k.period for k in b.cells if k.period}

    def year(p: int) -> int:  # 월(YYYYMM)은 그 해로 — 연 값과 같은 해의 월 값은 막지 않음
        return p // 100 if p > 9999 else p

    if len(pa) == 1 and len(pb) == 1 and year(min(pa)) != year(min(pb)):
        return (
            f"분자({next(iter(pa))}) · 분모({next(iter(pb))})의 시점이 달라 비율을 내지 않음"
            " — 같은 시점의 분자 · 분모가 필요"
        )
    return None


def ratio(ins, args):
    s = float(args.get("scale", 100))
    out = binary(
        ins[0],
        ins[1],
        lambda x, y: None if y == 0 else x / y * s,
        kind="ratio",
        unit=units.ratio_unit(s),
    )
    if why := _period_clash(ins[0], ins[1]):
        out = out.derive({k: None for k in out.cells}, roles=out.roles, missing=[why])
    return out


def multiple(ins, args):
    return binary(ins[0], ins[1], _div, kind="number", unit="배")


def scale(ins, args):
    """값 × factor (결정 C4: 100으로 나누기 = factor 0.01, 천 명당 등).
    factor 가 10의 거듭제곱이면 자릿수도 그만큼 옮긴다 (12/07: 천명당 4.9 × 0.1 = 0.49 가 종류 기본
    자릿수로 0.5 가 되던 것). 원래 자릿수 = 공표 자릿수, 없으면 종류 규칙. 정해진 계산 규칙"""
    a, f = ins[0], float(args["factor"])
    digits = None
    if f > 0 and abs(math.log10(f) - round(math.log10(f))) < 1e-9:
        base = a.digits if a.digits is not None else units.digits_for(a.kind, a.unit, None, None)
        digits = max(0, base - round(math.log10(f)))
    return a.derive(
        {k: (None if v is None else v * f) for k, v in a.cells.items()},
        unit=args.get("unit", a.unit),
        digits=digits,
    )


# 시점 사이 변화: 입력 하나(시점이 여러 개인 값)면 from → to, 입력 둘이면 [이전, 나중]
def _change(ins: list[Frame], args: dict, fn, **kw) -> Frame:
    if len(ins) == 2:
        out = binary(ins[1], ins[0], fn, **kw)  # 나중, 이전
        old, new = ({k.period for k in f.cells} for f in ins)
        if len(old) == 1 and len(new) == 1 and old != new:
            out.meta = {"compare": [[next(iter(old)), next(iter(new))]]}
        return out
    a = ins[0]
    cells: dict[Key, float | None] = {}
    spans: list[list[int]] = []
    missing = list(a.missing)
    for _, g in a.groups("period").items():
        periods = sorted({k.period for k in g})
        p0 = args.get("from") or periods[0]
        p1 = args.get("to") or periods[-1]
        k0 = next((k for k in g if k.period == p0), None)
        k1 = next((k for k in g if k.period == p1), None)
        if k0 is None or k1 is None:
            some = k1 or k0 or next(iter(g))
            missing.append(f"{some.region or some.label}: {p0} 또는 {p1} 값 없음")
            cells[Key(some.region, p1, some.label)] = None
            continue
        x0, x1 = g[k0], g[k1]
        cells[k1] = None if x0 is None or x1 is None else fn(x1, x0)
        if [p0, p1] not in spans:
            spans.append([p0, p1])
    out = a.derive(cells, **kw)
    out.missing = missing
    # 어느 두 시점을 비교했는지 (12/07: 2021→2025 증감을 답 쓰기가 '전년 대비'로 씀 — 결과 칸에는
    # 나중 시점만 남아 기간을 알 수 없었음). 답 쓰기 입력 · 화면이 읽는다
    if spans:
        out.meta = {"compare": spans}
    return out


def change(ins, args):
    a = ins[0]
    return _change(ins, args, lambda new, old: new - old, unit=units.diff_unit(a.kind, a.unit))


def pct_change(ins, args):
    return _change(
        ins,
        args,
        lambda new, old: None if old == 0 else (new - old) / old * 100,
        kind="ratio",
        unit="%",
    )


def pp_change(ins, args):
    return _change(ins, args, lambda new, old: new - old, kind="ratio", unit="%p")


def cagr(ins, args):
    """연평균 증감률: (나중/이전)^(1/해 수) − 1. 해 수는 실제 시점 차이 (지수도 실제 기간)"""
    a = ins[0]
    cells: dict[Key, float | None] = {}
    for _, g in a.groups("period").items():
        ks = sorted(g, key=lambda k: k.period)
        k0 = next((k for k in ks if k.period == args.get("from")), ks[0])
        k1 = next((k for k in ks if k.period == args.get("to")), ks[-1])
        years = _years(k0.period, k1.period)
        x0, x1 = g[k0], g[k1]
        ok = x0 and x1 is not None and years > 0 and x0 > 0 and x1 >= 0
        cells[k1] = ((x1 / x0) ** (1 / years) - 1) * 100 if ok else None
    return a.derive(cells, kind="ratio", unit="%")


def _years(p0: int, p1: int) -> float:
    """시점 차이를 해로 (연간 2020 · 2025, 월 202001 · 202506).
    연간과 월이 섞이면(12/07: 연간 값 뒤에 올해 최신 달을 붙임) 연간 값을 그해 12월로 본다"""
    if (p0 > 9999) != (p1 > 9999):
        p0, p1 = (p if p > 9999 else p * 100 + 12 for p in (p0, p1))
    if p0 > 9999:
        return ((p1 // 100 - p0 // 100) * 12 + (p1 % 100 - p0 % 100)) / 12
    return float(p1 - p0)


OPS = {
    "add": add,
    "subtract": subtract,
    "diff": diff,
    "multiply": multiply,
    "divide": divide,
    "ratio": ratio,
    "multiple": multiple,
    "scale": scale,
    "change": change,
    "pct_change": pct_change,
    "pp_change": pp_change,
    "cagr": cagr,
}
