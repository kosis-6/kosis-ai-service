"""순위 · 고르기: 순위 · 상위/하위 N · 상위 % · 가장 큰/작은 곳 · 거르기 ·
교집합 · 합집합 · 골라내기.

- over: 순위를 매기는 축. 기본은 칸마다 달라지는 축(지역 우선),
  by 를 주면 by 가 아닌 축 (결정 A3 · A4: "시도마다 국적 상위 3" = by region → over label).
  나머지 축이 같은 칸끼리 따로 순위.
- 합계 · 소계 · 기타 칸(roles)과 exclude 이름은 뺀다 (결정 C1). 공동이면 모두 (결정 C2).
- 고르기 결과는 고른 칸의 값을 그대로 담은 Frame (몇 위인지 · 얼마인지 같이 보여 줄 수 있게).
"""

from app.askflow.exec.align import pairs
from app.askflow.exec.frame import DIMS, Frame, Key

CMP = {
    "gt": lambda x, y: x > y,
    "ge": lambda x, y: x >= y,
    "lt": lambda x, y: x < y,
    "le": lambda x, y: x <= y,
    "eq": lambda x, y: _r(x) == _r(y),
    "ne": lambda x, y: _r(x) != _r(y),
    "above": lambda x, y: x > y,
    "below": lambda x, y: x < y,
}


def _r(v: float) -> float:
    """비교용 반올림: 빼기로 만든 값의 소수점 끝 오차(2.71 vs 2.7099999…)로
    공동 순위를 놓치지 않게 (12/05 점검)."""
    return round(v, 9)


def rank_over(f: Frame, args: dict) -> str:
    if args.get("over"):
        return args["over"]
    by = args.get("by") or []
    by = [by] if isinstance(by, str) else by
    vary = [d for d in f.varying() if d not in by]
    if "region" in vary:
        return "region"
    return vary[0] if vary else "region"


def _candidates(f: Frame, args: dict, over: str) -> dict[tuple, list[tuple[Key, float]]]:
    excl = set(args.get("exclude") or [])
    out: dict[tuple, list[tuple[Key, float]]] = {}
    for rest, g in f.groups(over).items():
        out[rest] = [
            (k, v)
            for k, v in g.items()
            if v is not None and f.is_detail(k) and k.get(over) not in excl
        ]
    return out


def _desc(args: dict, default: bool = True) -> bool:
    order = args.get("order")
    return default if order is None else order != "asc"


def _kept(a: Frame, cells: dict[Key, float | None]) -> Frame:
    """고른 칸만 남긴 Frame. 값을 새로 계산하지 않았으니 공표 자릿수 · 글을 이어받는다
    (12/06: 상위 5곳 합계출산율 1.028 이 1.0 으로 보이던 것)."""
    return a.derive(cells, digits=a.digits, text={k: t for k, t in a.text.items() if k in cells})


def rank(f, args):
    a = f[0]
    over = rank_over(a, args)
    desc = _desc(args)
    cells = {}
    for _, items in _candidates(a, args, over).items():
        vals = sorted((_r(v) for _, v in items), reverse=desc)
        for k, v in items:
            cells[k] = float(vals.index(_r(v)) + 1)  # 공동 1, 1, 3
    return a.derive(cells, kind="number", unit="위")


def _top(a: Frame, args: dict, n: int | None, desc: bool, pct: float | None = None) -> Frame:
    over = rank_over(a, args)
    ties = args.get("ties", True)
    cells = {}
    for _, items in _candidates(a, args, over).items():
        items = sorted(items, key=lambda kv: kv[1], reverse=desc)
        m = n if n is not None else max(1, round(len(items) * pct / 100))
        if not items:
            continue
        cut = _r(items[min(m, len(items)) - 1][1])
        chosen = (
            [kv for kv in items if (_r(kv[1]) >= cut if desc else _r(kv[1]) <= cut)]
            if ties
            else items[:m]
        )
        cells.update(dict(chosen))
    return _kept(a, cells)


def top_n(f, args):
    return _top(f[0], args, int(args["n"]), _desc(args))


def bottom_n(f, args):
    return _top(f[0], args, int(args["n"]), _desc(args, default=False))


def top_pct(f, args):
    return _top(f[0], args, None, _desc(args), pct=float(args["pct"]))


def argmax(f, args):
    return _top(f[0], {**args, "ties": True}, 1, True)


def argmin(f, args):
    return _top(f[0], {**args, "ties": True}, 1, False)


def filter_(f, args):
    """conditions: [{연산: 숫자 또는 Frame(run 이 id 를 바꿔 넣음)}], match all|any,
    every_period: 시점마다 모두 맞아야 그 지역을 남김 (결정 C5: 다른 값과 비교)"""
    a = f[0]
    conds = args.get("conditions") or []
    hits: dict[Key, list[bool]] = {k: [] for k in a.cells}
    for cond in conds:
        ((op, ref),) = cond.items()
        if isinstance(ref, Frame):
            got, _ = pairs(a, ref)
            for k, x, y in got:
                hits[k].append(x is not None and y is not None and CMP[op](x, y))
        else:
            for k, x in a.cells.items():
                hits[k].append(x is not None and CMP[op](x, float(ref)))
    test = any if args.get("match") == "any" else all
    keep = {k for k, h in hits.items() if h and test(h) and a.is_detail(k)}
    if args.get("every_period"):
        by_place: dict[tuple, list[Key]] = {}
        for k in a.cells:
            by_place.setdefault(k.without("period"), []).append(k)
        keep = {k for ks in by_place.values() if all(x in keep for x in ks) for k in ks}
    return _kept(a, {k: v for k, v in a.cells.items() if k in keep})


def _names(f: Frame, over: str) -> set:
    return {k.get(over) for k in f.cells}


def intersect(f, args):
    over = args.get("over") or rank_over(f[0], args)
    common = set.intersection(*(_names(x, over) for x in f))
    a = f[0]
    return _kept(a, {k: v for k, v in a.cells.items() if k.get(over) in common})


def union(f, args):
    cells = {}
    for x in f:
        cells.update({k: v for k, v in x.cells.items() if k not in cells})
    if len({x.digits for x in f}) == 1:  # 자릿수가 같은 값끼리 합친 것만 이어받는다
        return _kept(f[0], cells)
    return f[0].derive(cells)


def pick(f, args):
    """첫 입력에서 둘째 입력에 있는 지역(또는 over 축 이름)만 남김"""
    a, b = f
    over = args.get("over") or next((d for d in DIMS if d in b.varying()), "region")
    names = _names(b, over)
    return _kept(a, {k: v for k, v in a.cells.items() if k.get(over) in names})


OPS = {
    "rank": rank,
    "top_n": top_n,
    "bottom_n": bottom_n,
    "top_pct": top_pct,
    "argmax": argmax,
    "argmin": argmin,
    "filter": filter_,
    "intersect": intersect,
    "union": union,
    "pick": pick,
}
