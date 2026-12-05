"""두 값 짝짓기 (결정 A2).

1. 한쪽이 칸 하나뿐이면(전국 값 하나 · 시점 하나) 다른 쪽 모든 칸에 그 값을 쓴다
2. 아니면 B에서 칸마다 달라지는 축(예: 지역)이 같은 칸끼리 짝짓는다
   (A가 지역 × 시점이고 B가 지역만 달라지면 → 지역이 같은 칸)
3. 짝이 없거나 둘 이상이면 그 칸은 '못 냄'
"""

from collections.abc import Callable

from app.askflow.exec.frame import Frame, Key

Pair = tuple[Key, float | None, float | None]


def pairs(a: Frame, b: Frame) -> tuple[list[Pair], list[str]]:
    missing: list[str] = []
    if len(b.cells) == 1:
        (bv,) = b.cells.values()
        return [(k, v, bv) for k, v in sorted(a.cells.items())], missing
    if len(a.cells) == 1:
        (av,) = a.cells.values()
        return [(k, av, v) for k, v in sorted(b.cells.items())], missing
    if set(a.cells) == set(b.cells):
        return [(k, a.cells[k], b.cells[k]) for k in sorted(a.cells)], missing
    dims = b.varying() or a.varying()
    index: dict[tuple, list[Key]] = {}
    for k in b.cells:
        index.setdefault(tuple(k.get(d) for d in dims), []).append(k)
    out = []
    for k, v in sorted(a.cells.items()):
        match = index.get(tuple(k.get(d) for d in dims), [])
        if len(match) == 1:
            out.append((k, v, b.cells[match[0]]))
        else:
            out.append((k, v, None))
            missing.append(f"{_name(k)}: 짝이 되는 값 {'없음' if not match else '여럿'}")
    return out, missing


def binary(a: Frame, b: Frame, fn: Callable[[float, float], float | None], **kw) -> Frame:
    """칸마다 fn(a, b). 한쪽이 None 이거나 fn 이 None(0으로 나누기 등)이면 그 칸은 못 냄"""
    got, missing = pairs(a, b)
    base = a if len(a.cells) >= len(b.cells) else b
    cells: dict[Key, float | None] = {}
    for k, x, y in got:
        if x is None or y is None:
            cells[k] = None
            continue
        r = fn(x, y)
        cells[k] = r
        if r is None:
            missing.append(f"{_name(k)}: 계산할 수 없음 (0으로 나누기 등)")
    roles = {**b.roles, **a.roles}
    out = base.derive(cells, roles=roles, **kw)
    out.missing = [*a.missing, *b.missing, *missing]
    out.source = [*a.source, *[s for s in b.source if s not in a.source]]
    return out


def _name(k: Key) -> str:
    return " · ".join(str(x) for x in (k.region, k.period or "", k.label) if x)
