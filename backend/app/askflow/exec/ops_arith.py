"""산술 연산: 더하기 · 빼기 · 곱하기 · 나누기 · 비율 · 차이 · 배수 · scale ·
증감 · 증감률 · %p · 연평균.

함수 모양: fn(inputs: list[Frame], args: dict) -> Frame.
args 의 from · to 는 run 이 실제 시점(int)으로 바꿔 넘긴다.
증감 · 증감률은 항상 '나중 − 이전'(결정 C3).
"""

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


def ratio(ins, args):
    s = float(args.get("scale", 100))
    return binary(
        ins[0],
        ins[1],
        lambda x, y: None if y == 0 else x / y * s,
        kind="ratio",
        unit=units.ratio_unit(s),
    )


def multiple(ins, args):
    return binary(ins[0], ins[1], _div, kind="number", unit="배")


def scale(ins, args):
    """값 × factor (결정 C4: 100으로 나누기 = factor 0.01, 천 명당 등)"""
    a, f = ins[0], float(args["factor"])
    return a.derive(
        {k: (None if v is None else v * f) for k, v in a.cells.items()},
        unit=args.get("unit", a.unit),
    )


# 시점 사이 변화: 입력 하나(시점이 여러 개인 값)면 from → to, 입력 둘이면 [이전, 나중]
def _change(ins: list[Frame], args: dict, fn, **kw) -> Frame:
    if len(ins) == 2:
        return binary(ins[1], ins[0], fn, **kw)  # 나중, 이전
    a = ins[0]
    cells: dict[Key, float | None] = {}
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
    out = a.derive(cells, **kw)
    out.missing = missing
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
    """시점 차이를 해로 (연간 2020 · 2025, 월 202001 · 202506)"""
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
