"""검정 · 예측 결과(ops_infer 의 meta)를 SVG 그림 하나로 (12/06 밤 실험).

화면(채팅)과 보고서가 같은 그림을 그대로 넣을 수 있게 서버에서 SVG 글을 만든다 — 데이터에서만 그리고
LLM 은 부르지 않는다. 색은 화면 차트(Chart.tsx · chartFormat.ts)와 같은 값.

그림 종류 (meta.viz.type)
  trend_fit       점(실제 값) + 맞춘 직선
  slope_compare   두 값의 점 + 각각 맞춘 직선 (변화 속도 비교)
  forecast        실제 값 선 + 예측 점선 + 예측구간 띠
  break_fit       점 + 기준 시점 앞뒤로 따로 맞춘 직선 + 기준 세로선
  groups          묶음마다 값 점 + 평균 막대(가로선)
  paired          두 값의 시점별 선 두 개
  scatter         짝 점 + 회귀 직선
  histogram       값 막대그래프(구간) + 같은 평균 · 표준편차의 정규분포 곡선
  dist_fit        구간 순(나이 순) 건수 막대 + 건수로 가중한 평균 · 표준편차의 정규분포 곡선
  stacked_share   묶음마다 100% 누적 막대 (교차표 구성비)
"""

from __future__ import annotations

import math
from html import escape
from typing import Any

SERIES = "#245941"
MUTED = "#5f7265"
GRID = "#e1e9df"
COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300"]
BAND = "#cfe0d4"
W, H = 640, 320
L, R, T, B = 64, 16, 36, 40  # 여백


def svg(meta: dict[str, Any]) -> str | None:
    """meta → SVG 글. 그릴 수 없으면 None"""
    kind = (meta.get("viz") or {}).get("type")
    fn = DRAW.get(kind)
    if fn is None:
        return None
    try:
        body = fn(meta)
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError):
        return None
    if not body:
        return None
    title = escape(str(meta.get("title") or ""))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" role="img"'
        f' aria-label="{title}" font-family="Pretendard, Noto Sans KR, NanumGothic, sans-serif"'
        ' font-size="11">'
        f'<rect width="{W}" height="{H}" fill="#fff"/>'
        f'<text x="{L}" y="20" font-size="13" font-weight="600" fill="#1d2b22">{title}</text>'
        f"{body}</svg>"
    )


# ── 축 ───────────────────────────────────────────────────────────────────────


class Axis:
    def __init__(self, lo: float, hi: float, a: float, b: float, nice: bool = True):
        if lo == hi:
            lo, hi = lo - 1, hi + 1
        if nice:
            lo, hi, self.step = _nice(lo, hi)
        else:
            self.step = None
        self.lo, self.hi, self.a, self.b = lo, hi, a, b

    def __call__(self, v: float) -> float:
        return self.a + (v - self.lo) / (self.hi - self.lo) * (self.b - self.a)

    def ticks(self) -> list[float]:
        if not self.step:
            return []
        n = int(round((self.hi - self.lo) / self.step))
        return [self.lo + i * self.step for i in range(n + 1)]


def _nice(lo: float, hi: float, n: int = 5) -> tuple[float, float, float]:
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    return math.floor(lo / step) * step, math.ceil(hi / step) * step, step


def _fmt(v: float) -> str:
    a = abs(v)
    if a >= 1e8:
        return f"{v / 1e8:,.1f}억".replace(".0억", "억")
    if a >= 1e4:
        return f"{v / 1e4:,.1f}만".replace(".0만", "만")
    if a >= 100 or float(v).is_integer():
        return f"{v:,.0f}"
    return f"{v:,.2f}".rstrip("0").rstrip(".")


def _frame(x: Axis, y: Axis, xticks: list[tuple[float, str]] | None = None) -> str:
    out = []
    for t in y.ticks():
        yy = y(t)
        out.append(f'<line x1="{L}" x2="{W - R}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="{GRID}"/>')
        out.append(
            f'<text x="{L - 6}" y="{yy + 4:.1f}" text-anchor="end" fill="{MUTED}">{_fmt(t)}</text>'
        )
    for v, label in xticks or []:
        xx = x(v)
        out.append(
            f'<text x="{xx:.1f}" y="{H - B + 16}" text-anchor="middle" fill="{MUTED}">'
            f"{escape(label)}</text>"
        )
    out.append(f'<line x1="{L}" x2="{W - R}" y1="{H - B}" y2="{H - B}" stroke="{MUTED}"/>')
    return "".join(out)


def _year_ticks(lo: int, hi: int) -> list[tuple[float, str]]:
    span = hi - lo
    step = next(s for s in (1, 2, 5, 10, 20, 50) if span / s <= 8)
    first = math.ceil(lo / step) * step
    return [(float(t), str(t)) for t in range(first, hi + 1, step)]


def _line(pts: list[tuple[float, float]], color: str, dash: bool = False, w: float = 2) -> str:
    d = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    extra = ' stroke-dasharray="6 4"' if dash else ""
    return f'<polyline points="{d}" fill="none" stroke="{color}" stroke-width="{w}"{extra}/>'


def _dot(x: float, y: float, color: str, r: float = 3.5, tip: str = "") -> str:
    t = f"<title>{escape(tip)}</title>" if tip else ""
    return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{color}">{t}</circle>'


def _legend(items: list[tuple[str, str, str]]) -> str:
    """(색, 모양 line|dash|dot|band, 이름) → 오른쪽 위 범례"""
    out, x = [], W - R
    for color, shape, name in reversed(items):
        # 한글은 글자가 넓다 (12/07: '실제 분포'와 다음 범례가 겹침)
        w = sum(11 if ord(ch) > 0x2E80 else 7 for ch in name) + 34
        x -= w
        if shape == "band":
            out.append(f'<rect x="{x}" y="10" width="18" height="10" fill="{color}"/>')
        elif shape == "dot":
            out.append(_dot(x + 9, 15, color))
        else:
            out.append(_line([(x, 15), (x + 18, 15)], color, dash=shape == "dash"))
        out.append(f'<text x="{x + 22}" y="19" fill="{MUTED}">{escape(name)}</text>')
    return "".join(out)


def _ymax(vals: list[float], pad: float = 0.05) -> tuple[float, float]:
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or abs(hi) or 1
    return lo - span * pad, hi + span * pad


# ── 그림 ─────────────────────────────────────────────────────────────────────


def _trend_fit(meta: dict) -> str:
    s = meta["series"][0]
    pts = s["points"]
    x = Axis(pts[0][0], pts[-1][0], L, W - R, nice=False)
    y = Axis(*_ymax([v for _, v in pts] + [v for _, v in s["fit"]]), H - B, T)
    out = [_frame(x, y, _year_ticks(pts[0][0], pts[-1][0]))]
    out.append(_line([(x(p), y(v)) for p, v in s["fit"]], COLORS[1], dash=True))
    out += [_dot(x(p), y(v), SERIES, tip=f"{p} {_fmt(v)}") for p, v in pts]
    out.append(_legend([(SERIES, "dot", "실제 값"), (COLORS[1], "dash", "맞춘 추세선")]))
    return "".join(out)


def _slope_compare(meta: dict) -> str:
    """두 값의 시점별 점 + 맞춘 직선 (변화 속도 비교)"""
    rows = meta["series"][:2]
    allp = [p for s in rows for p, _ in s["points"]]
    vals = [v for s in rows for _, v in s["points"] + s["fit"]]
    x = Axis(min(allp), max(allp), L, W - R, nice=False)
    y = Axis(*_ymax(vals), H - B, T)
    out = [_frame(x, y, _year_ticks(min(allp), max(allp)))]
    legend = []
    for s, c in zip(rows, (COLORS[0], COLORS[1]), strict=False):
        out.append(_line([(x(p), y(v)) for p, v in s["fit"]], c, dash=True))
        out += [_dot(x(p), y(v), c, 3, f"{s['name']} {p} {_fmt(v)}") for p, v in s["points"]]
        legend.append((c, "dot", f"{s['name']} (기울기 {_fmt(s['slope'])}/년)"))
    out.append(_legend(legend))
    return "".join(out)


def _forecast(meta: dict) -> str:
    s = meta["series"][0]
    hist, fc = s["history"], s["forecast"]
    x0, x1 = hist[0][0], fc[-1][0]
    x = Axis(x0, x1, L, W - R, nice=False)
    vals = [v for _, v in hist] + [r[2] for r in fc] + [r[3] for r in fc]
    y = Axis(*_ymax(vals), H - B, T)
    out = [_frame(x, y, _year_ticks(x0, x1))]
    last = hist[-1]
    upper = [(x(last[0]), y(last[1]))] + [(x(r[0]), y(r[3])) for r in fc]
    lower = [(x(r[0]), y(r[2])) for r in reversed(fc)] + [(x(last[0]), y(last[1]))]
    poly = " ".join(f"{a:.1f},{b:.1f}" for a, b in upper + lower)
    out.append(f'<polygon points="{poly}" fill="{BAND}" opacity="0.8"/>')
    out.append(_line([(x(p), y(v)) for p, v in hist], SERIES))
    out.append(
        _line([(x(last[0]), y(last[1]))] + [(x(r[0]), y(r[1])) for r in fc], COLORS[1], True)
    )
    out += [_dot(x(r[0]), y(r[1]), COLORS[1], 3, f"{r[0]} 예측 {_fmt(r[1])}") for r in fc]
    xl = x(last[0])
    out.append(f'<line x1="{xl:.1f}" x2="{xl:.1f}" y1="{T}" y2="{H - B}" stroke="{MUTED}"'
               ' stroke-dasharray="2 3"/>')  # fmt: skip
    pct = int((1 - meta.get("alpha", 0.05)) * 100)
    out.append(
        _legend(
            [
                (SERIES, "line", "실제 값"),
                (COLORS[1], "dash", "예측(공식 추계 아님)"),
                (BAND, "band", f"{pct}% 예측구간"),
            ]
        )  # fmt: skip
    )
    return "".join(out)


def _break_fit(meta: dict) -> str:
    s = meta["series"][0]
    pts = s["points"]
    x = Axis(pts[0][0], pts[-1][0], L, W - R, nice=False)
    y = Axis(*_ymax([v for _, v in pts]), H - B, T)
    out = [_frame(x, y, _year_ticks(pts[0][0], pts[-1][0]))]
    out += [_dot(x(p), y(v), SERIES, 3, f"{p} {_fmt(v)}") for p, v in pts]
    out.append(_line([(x(p), y(v)) for p, v in s["fit_before"]], COLORS[0], True))
    out.append(_line([(x(p), y(v)) for p, v in s["fit_after"]], COLORS[1], True))
    xa = x(s["at"] - 0.5)
    out.append(f'<line x1="{xa:.1f}" x2="{xa:.1f}" y1="{T}" y2="{H - B}" stroke="{MUTED}"'
               ' stroke-dasharray="2 3"/>')  # fmt: skip
    out.append(_legend([(COLORS[0], "dash", f"{s['at']} 앞 추세"),
                        (COLORS[1], "dash", f"{s['at']}부터 추세")]))  # fmt: skip
    return "".join(out)


def _groups(meta: dict) -> str:
    gs = meta["groups"]
    vals = [v for g in gs for v in g["values"]]
    x = Axis(-0.5, len(gs) - 0.5, L, W - R, nice=False)
    y = Axis(*_ymax(vals), H - B, T)
    out = [_frame(x, y, [(i, g["name"]) for i, g in enumerate(gs)])]
    for i, g in enumerate(gs):
        c = COLORS[i % len(COLORS)]
        n = len(g["values"])
        for j, v in enumerate(sorted(g["values"])):
            jitter = ((j % 5) - 2) * 6 if n > 1 else 0
            out.append(_dot(x(i) + jitter, y(v), c, 3.5, _fmt(v)))
        ym = y(g["mean"])
        out.append(f'<line x1="{x(i) - 30:.1f}" x2="{x(i) + 30:.1f}" y1="{ym:.1f}" y2="{ym:.1f}"'
                   f' stroke="{c}" stroke-width="3"/>')  # fmt: skip
        out.append(f'<text x="{x(i) + 34:.1f}" y="{ym + 4:.1f}" fill="{c}">평균 {_fmt(g["mean"])}'
                   "</text>")  # fmt: skip
    return "".join(out)


def _paired(meta: dict) -> str:
    rows = meta["pairs"]
    labels = [r[0] for r in rows]
    x = Axis(0, max(1, len(rows) - 1), L + 10, W - R - 10, nice=False)
    y = Axis(*_ymax([r[1] for r in rows] + [r[2] for r in rows]), H - B, T)
    step = max(1, len(rows) // 8)
    out = [_frame(x, y, [(i, labels[i]) for i in range(0, len(rows), step)])]
    for j, c in ((1, COLORS[0]), (2, COLORS[1])):
        out.append(_line([(x(i), y(r[j])) for i, r in enumerate(rows)], c))
        out += [_dot(x(i), y(r[j]), c, 3, f"{r[0]} {_fmt(r[j])}") for i, r in enumerate(rows)]
    names = (meta.get("title") or "").split("(")[0]
    out.append(_legend([(COLORS[0], "line", "앞 값"), (COLORS[1], "line", "뒤 값")]))
    return "".join(out) if names is not None else ""


def _scatter(meta: dict) -> str:
    pts = meta["points"]
    xs, ys = [p[1] for p in pts], [p[2] for p in pts]
    x = Axis(*_ymax(xs), L, W - R)
    y = Axis(*_ymax(ys), H - B, T)
    out = [_frame(x, y, [(t, _fmt(t)) for t in x.ticks()])]
    f = meta["fit"]
    out.append(
        _line(
            [
                (x(x.lo), y(f["intercept"] + f["slope"] * x.lo)),
                (x(x.hi), y(f["intercept"] + f["slope"] * x.hi)),
            ],
            COLORS[1],
            True,
        )  # fmt: skip
    )
    for name, a, b in pts:
        out.append(_dot(x(a), y(b), SERIES, 4, f"{name}: {_fmt(a)}, {_fmt(b)}"))
        if len(pts) <= 20:
            out.append(f'<text x="{x(a) + 6:.1f}" y="{y(b) - 5:.1f}" fill="{MUTED}"'
                       f' font-size="10">{escape(str(name))}</text>')  # fmt: skip
    axes = meta.get("axes") or []
    if len(axes) == 2:  # 축 이름 (계획의 names)
        out.append(f'<text x="{W - R}" y="{H - 6}" text-anchor="end" fill="{MUTED}">'
                   f"가로: {escape(axes[0])} · 세로: {escape(axes[1])}</text>")  # fmt: skip
    out.append(_legend([(SERIES, "dot", "지역 · 시점"), (COLORS[1], "dash", "회귀 직선")]))
    return "".join(out)


def _histogram(meta: dict) -> str:
    v = sorted(meta["values"])
    n = len(v)
    k = max(4, min(12, int(math.ceil(math.log2(n) + 1))))
    lo, hi = v[0], v[-1]
    width = (hi - lo) / k or 1
    counts = [0] * k
    for a in v:
        counts[min(k - 1, int((a - lo) / width))] += 1
    mean = sum(v) / n
    sd = math.sqrt(sum((a - mean) ** 2 for a in v) / max(1, n - 1)) or width
    x = Axis(lo - width * 0.5, hi + width * 0.5, L, W - R)
    peak = max(counts)
    y = Axis(0, peak * 1.25, H - B, T)
    out = [_frame(x, y, [(t, _fmt(t)) for t in x.ticks()])]
    for i, c in enumerate(counts):
        x0, x1 = x(lo + i * width), x(lo + (i + 1) * width)
        out.append(f'<rect x="{x0 + 1:.1f}" y="{y(c):.1f}" width="{max(1, x1 - x0 - 2):.1f}"'
                   f' height="{y(0) - y(c):.1f}" fill="{SERIES}" opacity="0.75"/>')  # fmt: skip
    curve = []
    for i in range(61):
        a = x.lo + (x.hi - x.lo) * i / 60
        dens = math.exp(-0.5 * ((a - mean) / sd) ** 2) / (sd * math.sqrt(2 * math.pi))
        curve.append((x(a), y(dens * n * width)))
    out.append(_line(curve, COLORS[1], True))
    out.append(_legend([(SERIES, "band", "값 개수"), (COLORS[1], "dash", "정규분포 곡선")]))
    return "".join(out)


def _dist_fit(meta: dict) -> str:
    """구간 순(나이 순) 막대 + 같은 평균 · 표준편차의 정규분포 곡선 (12/07 세진: 종 모양과 비교).
    구간 너비가 1이 아니면 막대 높이는 '너비 1당 건수'로 맞춘다 (곡선과 같은 눈금)"""
    bins, n, mean, sd = meta["bins"], meta["n"], meta["mean"], meta["sd"]
    dens = [(lo, hi, c / (hi - lo)) for lo, hi, c, _ in bins]
    lo0, hi0 = bins[0][0], bins[-1][1]
    pad = (hi0 - lo0) * 0.02
    x = Axis(lo0 - pad, hi0 + pad, L, W - R, nice=False)
    peak_curve = n / (sd * math.sqrt(2 * math.pi))
    y = Axis(0, max(max(d for _, _, d in dens), peak_curve) * 1.15, H - B, T)
    step = next(s for s in (1, 2, 5, 10, 20, 50, 100) if (hi0 - lo0) / s <= 10)
    first = math.ceil(lo0 / step) * step
    ticks = [(float(t), f"{t:g}") for t in range(int(first), int(hi0) + 1, step)]
    out = [_frame(x, y, ticks)]
    unit = meta.get("unit") or ""
    for lo, hi, d in dens:
        x0, x1 = x(lo), x(hi)
        gap = 0.5 if x1 - x0 > 3 else 0
        out.append(
            f'<rect x="{x0 + gap:.1f}" y="{y(d):.1f}" width="{max(0.8, x1 - x0 - 2 * gap):.1f}"'
            f' height="{y(0) - y(d):.1f}" fill="{SERIES}" opacity="0.8">'
            f"<title>{lo:g}~{hi - 1:g}: {d * (hi - lo):,.0f}{escape(unit)}</title></rect>"
        )
    curve = []
    for i in range(121):
        a = x.lo + (x.hi - x.lo) * i / 120
        pdf = math.exp(-0.5 * ((a - mean) / sd) ** 2) / (sd * math.sqrt(2 * math.pi))
        curve.append((x(a), y(pdf * n)))
    out.append(_line(curve, COLORS[1], w=2.5))
    out.append(
        f'<text x="{W - R}" y="{H - 8}" text-anchor="end" fill="{MUTED}">'
        f"평균 {mean:,.1f} · 표준편차 {sd:,.1f} · 겹침 {meta['overlap'] * 100:.0f}%</text>"
    )
    out.append(_legend([(SERIES, "band", "실제 분포"), (COLORS[1], "line", "정규분포 곡선")]))
    return "".join(out)


def _stacked_share(meta: dict) -> str:
    rows, cols, table = meta["rows"], meta["cols"], meta["table"]
    x = Axis(0, 100, L + 40, W - R, nice=False)
    bar_h = min(36, (H - T - B) / max(1, len(rows)) - 10)
    out = []
    for i, (name, r) in enumerate(zip(rows, table, strict=True)):
        total = sum(r) or 1
        top = T + 14 + i * (bar_h + 12)
        out.append(f'<text x="{L + 34}" y="{top + bar_h / 2 + 4:.1f}" text-anchor="end"'
                   f' fill="{MUTED}">{escape(name)}</text>')  # fmt: skip
        acc = 0.0
        for j, v in enumerate(r):
            share = v / total * 100
            c = COLORS[j % len(COLORS)]
            out.append(f'<rect x="{x(acc):.1f}" y="{top:.1f}" width="{x(acc + share) - x(acc):.1f}"'
                       f' height="{bar_h:.1f}" fill="{c}"><title>{escape(cols[j])} {share:.1f}%'
                       "</title></rect>")  # fmt: skip
            if share >= 7:
                out.append(f'<text x="{x(acc + share / 2):.1f}" y="{top + bar_h / 2 + 4:.1f}"'
                           f' text-anchor="middle" fill="#fff">{share:.0f}%</text>')  # fmt: skip
            acc += share
    out.append(_legend([(COLORS[j % len(COLORS)], "band", c) for j, c in enumerate(cols)]))
    return "".join(out)


DRAW = {
    "trend_fit": _trend_fit,
    "slope_compare": _slope_compare,
    "forecast": _forecast,
    "break_fit": _break_fit,
    "groups": _groups,
    "paired": _paired,
    "scatter": _scatter,
    "histogram": _histogram,
    "dist_fit": _dist_fit,
    "stacked_share": _stacked_share,
}


# ── 보고서 · 화면용 표 (항목 · 값 · 뜻) — LLM 없이 meta 에서 (12/07 세진: 수치는 본문 말고 표로) ──


def _pv(p: float | None) -> str:
    if p is None:
        return "-"
    return "0.001 미만" if p < 0.001 else f"{p:.3f}"


def _n(v: float | None, d: int = 2) -> str:
    if v is None:
        return "-"
    return f"{v:,.0f}" if abs(v) >= 1000 else f"{v:,.{d}f}"


def rows(meta: dict[str, Any]) -> list[list[str]]:
    """검정 · 예측 결과 → [[항목, 값, 뜻]]. 숫자는 meta 에서만 (계산하지 않고 옮기기만)"""
    t, out = meta.get("test"), []
    a = meta.get("alpha") or 0.05
    if meta.get("h0"):
        from app.askflow.exec.ops_infer import H1

        out.append(["귀무가설 (H0)", meta["h0"], "확인한 가정 — 기각되면 아래 대립가설 쪽"])
        if h1 := H1.get(t):
            out.append(["대립가설 (H1)", h1, "귀무가설이 기각될 때 받아들이는 주장"])
        out.append(["유의수준", f"{a:g}", "p값이 이보다 작으면 가정을 기각"])

    def judge(p: float | None, what: str = "가정") -> None:
        if p is None:
            return
        rej = p < a
        out.append(
            [
                "p값 · 판정",
                f"{_pv(p)} → {'기각' if rej else '기각하지 못함'}",
                f"{what}과 다르다고 볼 근거가 {'있음' if rej else '없음'}",
            ]
        )

    if t == "trend":
        for s in meta.get("series") or []:
            nm = f"{s['name']} " if s.get("name") else ""
            lo, hi = s.get("slope_ci") or [None, None]
            out.append(
                [
                    f"{nm}기울기",
                    f"{_n(s['slope'])}{s.get('unit', '')} (95% {_n(lo)}~{_n(hi)})",
                    "1년에 늘거나 주는 양",
                ]
            )
            out.append(
                [
                    f"{nm}R²",
                    f"{s['r2']:.2f}",
                    "직선 추세가 값의 움직임을 설명하는 정도(1에 가까울수록)",
                ]
            )
            out.append([f"{nm}t 검정 p", _pv(s["p_t"]), "직선 추세가 없다는 가정에 대한 p값"])
            out.append(
                [
                    f"{nm}맨-켄달 타우 · p",
                    f"{s['tau']:.2f} · {_pv(s['p_mk'])}",
                    "순위로 본 증가(+) · 감소(−) 경향, 분포 가정 없음",
                ]
            )
    elif t == "slope_compare":
        for s in meta.get("series") or []:
            out.append(
                [
                    f"{s['name']} 연간 변화",
                    f"{_n(s['slope'])}{s.get('unit', '')}",
                    "1년에 늘거나 주는 양 (맞춘 직선의 기울기)",
                ]
            )
        judge(meta.get("p"), "변화 크기가 같다는 가정")
    elif t == "distribution_fit":
        judge(meta.get("p"), "정규분포 모양이라는 가정")
        out += [
            [
                "가중 평균 · 표준편차",
                f"{_n(meta['mean'], 1)} · {_n(meta['sd'], 1)}",
                "분포의 가운데와 퍼짐",
            ],
            [
                "정규분포와 겹침",
                f"{meta['overlap'] * 100:.1f}%",
                "같은 평균 · 표준편차의 정규분포와 겹치는 정도(100%면 똑같음)",
            ],
            [
                "어긋남 크기 w",
                f"{meta['w']:.2f}",
                "0.1 작음 · 0.3 중간 · 0.5 큼 (건수가 많을 때는 p값보다 이것으로)",
            ],
            ["왜도", f"{meta['skew']:.2f}", "0이면 좌우 대칭, 음수면 작은 값 쪽 꼬리가 김"],
            ["첨도", f"{meta['kurtosis']:.2f}", "0이면 정규분포만큼 뾰족, 음수면 더 평평"],
            [
                "봉우리",
                " · ".join(f"{x:g} 근처" for x in meta.get("peaks") or []) or "-",
                "정규분포는 봉우리가 하나",
            ],
        ]
    elif t == "normality":
        judge(meta.get("p"), "정규분포를 따른다는 가정")
        out += [
            ["샤피로-윌크 W", f"{meta['w']:.3f}", "1에 가까울수록 정규분포에 가까움"],
            [
                "왜도 · 첨도",
                f"{meta['skew']:.2f} · {meta['kurtosis']:.2f}",
                "0이면 정규분포와 같은 모양",
            ],
            ["값 개수", str(len(meta.get("values") or [])), "20개 미만이면 검정 힘이 약함"],
        ]
    elif t == "correlation":
        judge(meta.get("p"), "상관이 없다는 가정")
        lo, hi = meta.get("r_ci") or [None, None]
        out += [
            ["피어슨 r", f"{meta['r']:.2f} (95% {_n(lo)}~{_n(hi)})", "−1~1, 0이면 직선 관계 없음"],
            [
                "스피어만 rho · p",
                f"{meta['rho']:.2f} · {_pv(meta.get('p_spearman'))}",
                "순위로 본 관계",
            ],
        ]
    elif t == "chi_square":
        judge(meta.get("p"), "두 분류가 서로 독립이라는 가정")
        out.append(
            [
                "크라메르 V",
                f"{meta['cramers_v']:.2f}",
                "0이면 관계 없음, 0.1 작음 · 0.3 중간 · 0.5 큼",
            ]
        )
    elif t == "paired":
        judge(meta.get("p"), "짝끼리 차이가 0이라는 가정")
        lo, hi = meta.get("diff_ci") or [None, None]
        out.append(
            [
                "평균 차이",
                f"{_n(meta.get('mean_diff'))} (95% {_n(lo)}~{_n(hi)})",
                "짝끼리 뺀 값의 평균",
            ]
        )
    elif t == "groups":
        judge(meta.get("p"), "묶음들의 값이 같다는 가정")
        r = meta.get("result") or {}
        for g in meta.get("groups") or []:
            out.append(
                [f"{g['name']} 평균", f"{_n(g['mean'])} ({g['n']}개)", "묶음 안 값들의 평균"]
            )
        if "diff" in r:
            lo, hi = r.get("diff_ci") or [None, None]
            out.append(
                ["평균 차이", f"{_n(r['diff'])} (95% {_n(lo)}~{_n(hi)})", "첫 묶음 − 둘째 묶음"]
            )
            out.append(["효과 크기 g", f"{r['hedges_g']:.2f}", "0.2 작음 · 0.5 중간 · 0.8 큼"])
        if "eta2" in r:
            out.append(
                [
                    "효과 크기 에타제곱",
                    f"{r['eta2']:.2f}",
                    "묶음 차이가 설명하는 몫(0.01 작음 · 0.06 중간 · 0.14 큼)",
                ]
            )
    elif t == "structural_break":
        for s2 in meta.get("series") or []:
            nm = f"{s2['name']} " if s2.get("name") else ""
            out.append(
                [
                    f"{nm}기준 앞 · 뒤 기울기",
                    f"{_n(s2['slope_before'])} → {_n(s2['slope_after'])}",
                    f"{s2['at']} 앞뒤 1년당 변화",
                ]
            )
            judge(s2.get("p"), "앞뒤 추세가 같다는 가정")
    elif t == "forecast":
        for s in meta.get("series") or []:
            nm = f"{s['name']} " if s.get("name") else ""
            for yr, m, lo, hi in s.get("forecast") or []:
                out.append(
                    [
                        f"{nm}{yr}년 예측",
                        f"{_n(m)} (95% {_n(lo)}~{_n(hi)})",
                        "실제 값이 아니라 지난 추세로 계산한 예측값과 예측구간",
                    ]
                )
            out.append(
                [
                    "예측 방법",
                    f"{s.get('model_ko')} (지난 {s.get('n')}개 시점)",
                    "모형 3개 중 맞혀 보기 오차가 가장 작은 것",
                ]
            )
            out.append(
                ["맞혀 보기 평균 오차율", f"{s.get('mape', 0):.1f}%", "가려 둔 최근 값을 맞힌 오차"]
            )
    else:
        judge(meta.get("p"))
    if not any(r[0] == "p값 · 판정" for r in out) and t not in (
        "trend",
        "forecast",
        "structural_break",
    ):
        judge(meta.get("p"))
    return out


def analyses(shown: list[dict]) -> list[dict[str, Any]]:
    """facts.shown 에서 검정 · 예측 결과를 골라 화면 · 보고서용 묶음으로:
    [{"from", "title", "kind", "p", "svg", "caveats", "how", "h0", "alpha"}]"""
    out = []
    for s in shown:
        m = s.get("meta")
        if not m or not m.get("test"):  # 검정 · 예측 결과만 (증감의 비교 시점 meta 는 아님)
            continue
        out.append(
            {
                "from": s.get("from"),
                # 결과 이름 (계획이 붙임, 예 '남자 연령 분포') — 같은 검정이 여럿일 때 구분
                "label": s.get("label"),
                "title": m.get("title"),
                "kind": m.get("test"),
                "h0": m.get("h0"),
                "alpha": m.get("alpha"),
                "p": m.get("p"),
                "how": m.get("how"),
                "caveats": m.get("caveats") or [],
                "svg": svg(m),
                "rows": rows(m),
            }
        )
    return out
