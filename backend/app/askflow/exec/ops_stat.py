"""묶어 세기: 합 · 평균(가중) · 중앙값 · 분위수 · 최빈 · 최소 · 최대 · 범위 ·
최대/최소 · 분산 · 표준편차 · 변동계수 · 개수 (결정 C7).

over: 어느 축을 따라 묶나. 없으면 칸마다 달라지는 축이 하나면 그 축, 여럿이면 지역(결정 A3).
합계 · 소계 · 기타 칸은 묶을 때 뺀다(결정 C1, roles). 값 없음 칸은 빼고 몇 칸 뺐는지 남긴다(C6).
구간 자료의 중앙값(grouped)은 각 구간의 [하한, 상한]을 args 로 받는다 — 이름에서 숫자를 읽지 않는다.
"""

import statistics

from app.askflow.exec import units
from app.askflow.exec.frame import Frame, Key


def default_over(f: Frame, args: dict) -> str:
    if args.get("over"):
        return args["over"]
    vary = f.varying()
    return vary[0] if len(vary) == 1 else "region"


def _reduce(f: Frame, args: dict, fn, **kw) -> Frame:
    over = default_over(f, args)
    cells: dict[Key, float | None] = {}
    missing = list(f.missing)
    for _, g in f.groups(over).items():
        vals = [v for k, v in g.items() if f.is_detail(k) and v is not None]
        skipped = sum(1 for k, v in g.items() if f.is_detail(k) and v is None)
        if skipped:
            missing.append(f"{over} 묶음에서 값 없는 칸 {skipped}개 뺌")
        key = _collapse(next(iter(g)), over)
        cells[key] = fn(vals) if vals else None
    return f.derive(cells, **kw, missing=missing)


def _collapse(k: Key, over: str) -> Key:
    blank = {"region": "", "period": 0, "label": ""}[over]
    return Key(**{**{"region": k.region, "period": k.period, "label": k.label}, over: blank})


def sum_(f, args):
    return _reduce(f[0], args, sum)


def mean(f, args):
    w = args.get("weights")  # run 이 id 를 Frame 으로 바꿔 넣음
    if isinstance(w, Frame):
        a = f[0]
        over = default_over(a, args)
        cells = {}
        for _, g in a.groups(over).items():
            num = den = 0.0
            for k, v in g.items():
                wk = w.cells.get(k)
                if a.is_detail(k) and v is not None and wk:
                    num += v * wk
                    den += wk
            cells[_collapse(next(iter(g)), over)] = num / den if den else None
        return a.derive(cells)
    return _reduce(f[0], args, statistics.fmean)


def median(f, args):
    if args.get("grouped"):
        return _reduce(f[0], args, lambda v: _grouped_quantile(v, args["grouped"], 0.5))
    return _reduce(f[0], args, statistics.median)


def quantile(f, args):
    q = float(args["q"])
    if args.get("grouped"):
        return _reduce(f[0], args, lambda v: _grouped_quantile(v, args["grouped"], q))
    return _reduce(f[0], args, lambda v: _quantile(sorted(v), q))


def _quantile(v: list[float], q: float) -> float:
    pos = (len(v) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def _grouped_quantile(counts: list[float], bounds: list, q: float) -> float | None:
    """구간 자료 분위수 (선형 보간, 근사): counts[i] 가 bounds[i]=[하한, 상한] 구간의 수"""
    if len(counts) != len(bounds) or not sum(counts):
        return None
    target = sum(counts) * q
    acc = 0.0
    for c, (lo, hi) in zip(counts, bounds, strict=True):
        if acc + c >= target and c:
            return lo + (target - acc) / c * (hi - lo)
        acc += c
    return bounds[-1][1]


def mode(f, args):
    """최빈: 수가 가장 많은 칸의 이름 (분포에서 가장 흔한 범주). 공동이면 모두"""
    a = f[0]
    over = default_over(a, args)
    out = a.derive({}, kind="label", unit="")
    for _, g in a.groups(over).items():
        vals = {k: v for k, v in g.items() if a.is_detail(k) and v is not None}
        key = _collapse(next(iter(g)), over)
        top = max(vals.values()) if vals else None
        out.cells[key] = top
        out.text[key] = ", ".join(str(k.get(over)) for k, v in vals.items() if v == top)
    return out


def min_(f, args):
    return _reduce(f[0], args, min)


def max_(f, args):
    return _reduce(f[0], args, max)


def range_(f, args):
    a = f[0]  # 범위 = 차이: 비율의 범위는 %p, 지수는 포인트 (D3)
    return _reduce(a, args, lambda v: max(v) - min(v), unit=units.diff_unit(a.kind, a.unit))


def max_min_ratio(f, args):
    return _reduce(
        f[0], args, lambda v: max(v) / min(v) if min(v) else None, kind="number", unit="배"
    )


def _var(v, args):
    if len(v) < 2:
        return 0.0 if v else None
    return statistics.variance(v) if args.get("kind") == "sample" else statistics.pvariance(v)


def variance(f, args):
    # 분산의 단위는 원래 단위의 제곱이라 붙이지 않는다 (예: %² 는 화면에서 오해만 낳음)
    return _reduce(f[0], args, lambda v: _var(v, args), kind="number", unit="")


def std(f, args):
    a = f[0]  # 표준편차는 차이의 크기: 비율이면 %p, 지수면 포인트
    return _reduce(
        a,
        args,
        lambda v: (_var(v, args) or 0) ** 0.5 if v else None,
        unit=units.diff_unit(a.kind, a.unit),
    )


def cv(f, args):
    def fn(v):
        m = statistics.fmean(v)
        return None if not m else ((_var(v, args) or 0) ** 0.5) / m * 100

    return _reduce(f[0], args, fn, kind="ratio", unit="%")


def count(f, args):
    a = f[0]
    n = sum(1 for k, v in a.cells.items() if (v is not None or k in a.text) and a.is_detail(k))
    return a.derive({Key(): float(n)}, kind="count", unit="개")


OPS = {
    "sum": sum_,
    "mean": mean,
    "median": median,
    "quantile": quantile,
    "mode": mode,
    "min": min_,
    "max": max_,
    "range": range_,
    "max_min_ratio": max_min_ratio,
    "variance": variance,
    "std": std,
    "cv": cv,
    "count": count,
}
