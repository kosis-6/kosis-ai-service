"""추이: 추이 요약 · 방향 · 정점 · 연속 · 교차 · 이동평균 · 기울기 · 누적 · 지수화.

한 지역(· 칸)의 시점 줄(series)마다 따로 계산한다. 시점 순서는 숫자 순서(연 2020 · 월 202001).
글로 된 결과(방향 · 시점 이름)는 Frame.text 에, 숫자는 cells 에.
"""

from app.askflow.exec import units
from app.askflow.exec.align import pairs
from app.askflow.exec.frame import Frame, Key
from app.askflow.exec.ops_arith import _years


def _series(a: Frame) -> list[list[tuple[Key, float | None]]]:
    return [sorted(g.items(), key=lambda kv: kv[0].period) for g in a.groups("period").values()]


def _when(p: int) -> str:
    """글에 넣는 시점: 2021 → '2021년', 202611 → '2026년 11월'"""
    return f"{p // 100}년 {p % 100}월" if p > 9999 else f"{p}년"


def _num(v: float, a: Frame) -> str:
    """글에 넣는 숫자도 보여 주기 규칙대로 반올림 (12/05 점검: 2.391954837598778 이 그대로 나옴)"""
    return units.show(v, a.kind, a.unit, a.digits)


def trend_summary(f, args):
    """처음 → 끝: 값은 증감(나중 − 처음), 글에 처음 · 끝 값과 증감률 · 연평균"""
    a = f[0]
    cells, text = {}, {}
    for s in _series(a):
        pts = [(k, v) for k, v in s if v is not None]
        if len(pts) < 2:
            continue
        (k0, x0), (k1, x1) = pts[0], pts[-1]
        cells[k1] = x1 - x0
        pct = (x1 - x0) / x0 * 100 if x0 else None
        yrs = _years(k0.period, k1.period)
        cagr = ((x1 / x0) ** (1 / yrs) - 1) * 100 if x0 and x0 > 0 and x1 >= 0 and yrs > 0 else None
        text[k1] = (
            f"{_when(k0.period)} {_num(x0, a)} → {_when(k1.period)} {_num(x1, a)}"
            + (f", 증감률 {pct:.1f}%" if pct is not None else "")
            + (f", 연평균 {cagr:.1f}%" if cagr is not None else "")
        )
    out = a.derive(cells, unit=units.diff_unit(a.kind, a.unit))
    out.text = text
    return out


def direction(f, args):
    a = f[0]
    out = a.derive({}, kind="label", unit="")
    tol = float(args.get("tolerance", 0))
    for s in _series(a):
        pts = [(k, v) for k, v in s if v is not None]
        if len(pts) < 2:
            continue
        (_, x0), (k1, x1) = pts[0], pts[-1]
        d = x1 - x0
        out.cells[k1] = d
        out.text[k1] = "증가" if d > tol else "감소" if d < -tol else "변화 없음"
    return out


def peaks(f, args):
    a = f[0]
    out = a.derive({}, kind="label")
    for s in _series(a):
        pts = [(k, v) for k, v in s if v is not None]
        if not pts:
            continue
        top = max(v for _, v in pts)
        ks = [k for k, v in pts if v == top]
        out.cells[ks[-1]] = top
        out.text[ks[-1]] = ", ".join(str(k.period) for k in ks)
    return out


def streak(f, args):
    """가장 긴 연속 증가(down=True 면 감소) 구간: 값 = 이어진 횟수, 글 = 시작~끝 시점"""
    a = f[0]
    down = args.get("direction") == "down"
    out = a.derive({}, kind="number", unit="회")
    for s in _series(a):
        pts = [(k, v) for k, v in s if v is not None]
        best = (0, None, None)
        run, start = 0, None
        for (k0, x0), (k1, x1) in zip(pts, pts[1:], strict=False):
            if (x1 < x0) if down else (x1 > x0):
                run, start = run + 1, start or k0
                if run > best[0]:
                    best = (run, start, k1)
            else:
                run, start = 0, None
        if pts:
            k_last = pts[-1][0]
            out.cells[k_last] = float(best[0])
            out.text[k_last] = f"{best[1].period}~{best[2].period}" if best[1] else "없음"
    return out


def crossover(f, args):
    """A가 B를 처음 넘은 시점 (지역마다)"""
    a, b = f
    got, _ = pairs(a, b)
    out = a.derive({}, kind="label")
    by_place: dict[tuple, list] = {}
    for k, x, y in got:
        by_place.setdefault(k.without("period"), []).append((k, x, y))
    for rows in by_place.values():
        rows.sort(key=lambda r: r[0].period)
        prev_below = None
        for k, x, y in rows:
            if x is None or y is None:
                continue
            if prev_below and x > y:
                out.cells[k] = x - y
                out.text[k] = str(k.period)
                break
            prev_below = x <= y
    return out


def moving_average(f, args):
    a, w = f[0], int(args["window"])
    cells = {}
    for s in _series(a):
        for i in range(w - 1, len(s)):
            win = [v for _, v in s[i - w + 1 : i + 1]]
            cells[s[i][0]] = sum(win) / w if all(v is not None for v in win) else None
    return a.derive(cells)


def slope(f, args):
    """최소제곱 기울기 (해당 1년당 변화). 미래로 늘리지 않음"""
    a = f[0]
    cells = {}
    for s in _series(a):
        pts = [(_years(s[0][0].period, k.period), v) for k, v in s if v is not None]
        if len(pts) < 2:
            continue
        mx = sum(x for x, _ in pts) / len(pts)
        my = sum(y for _, y in pts) / len(pts)
        den = sum((x - mx) ** 2 for x, _ in pts)
        cells[s[-1][0]] = sum((x - mx) * (y - my) for x, y in pts) / den if den else None
    return a.derive(cells, kind="number", unit=f"{a.unit}/년" if a.unit else "/년")


def cumulative(f, args):
    a = f[0]
    cells = {}
    for s in _series(a):
        acc = 0.0
        for k, v in s:
            acc = None if acc is None or v is None else acc + v
            cells[k] = acc
    return a.derive(cells)


def yoy_change(f, args):
    """해마다 직전 시점 대비 증감을 줄로.
    (12/07: change 는 처음 → 끝 값 하나만 내서 '연도별 전년 대비
    증감'을 상관 검정에 넣으면 값 하나가 모든 해에 붙어 nan). 첫 시점은 앞 값이 없어 빠진다.
    args.pct 이면 증감률(%)"""
    a, pct = f[0], bool(args.get("pct"))
    cells = {}
    for s in _series(a):
        for (_, prev), (k, v) in zip(s, s[1:], strict=False):
            if prev is None or v is None:
                cells[k] = None
            elif pct:
                cells[k] = (v - prev) / prev * 100 if prev else None
            else:
                cells[k] = v - prev
    if pct:
        return a.derive(cells, kind="ratio", unit="%")
    return a.derive(cells)


def index(f, args):
    """기준 시점 = 100 (args.base 는 run 이 실제 시점으로 바꿔 넘김)"""
    a, base = f[0], args.get("base")
    cells = {}
    for s in _series(a):
        b = next((v for k, v in s if k.period == base), None) if base else s[0][1]
        for k, v in s:
            cells[k] = v / b * 100 if b and v is not None else None
    return a.derive(cells, kind="index", unit="")


OPS = {
    "trend_summary": trend_summary,
    "direction": direction,
    "peaks": peaks,
    "streak": streak,
    "crossover": crossover,
    "moving_average": moving_average,
    "slope": slope,
    "cumulative": cumulative,
    "yoy_change": yoy_change,
    "index": index,
}
