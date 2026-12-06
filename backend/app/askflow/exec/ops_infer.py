"""통계 검정 · 예측 (12/06 밤 실험, ASKFLOW_STATS=1 일 때만 계획에 보임).

판단(어떤 검정 · 어떤 값 묶음)은 계획(LLM)이 하고, 여기서는 계산만 한다.
검정 결과는 Frame 하나: 값 = p값(예측은 예측값), 글(text) = 사람이 읽는 요약, meta = 구조화한 결과
(답 쓰기 · 차트 · 보고서가 읽음). 숫자는 모두 여기서만 만든다.

공통 주의 (meta.caveats 로 답에 넘김)
- 공식 통계는 대부분 표본이 아니라 전수 집계다. p값은 '이 정도 차이 · 추세가 우연한 변동으로도
  나올 만한가'를 보는 참고 값이지, 표본에서 모집단을 추론하는 뜻이 아니다.
- 상관 · 추세는 인과가 아니다.
- 예측은 공식 추계가 아니라 지난 값의 추세를 늘린 계산이다.

scipy · statsmodels 가 없으면 '못 냄'으로 돌린다 (앱 이미지 의존성 추가는 세진 결정 대기).
"""

from __future__ import annotations

import math
from typing import Any

from app.askflow.exec import units
from app.askflow.exec.align import pairs
from app.askflow.exec.frame import Frame, Key

ALPHA = 0.05
POPULATION_NOTE = (
    "공식 통계는 대부분 전수 집계라, p값은 '우연한 변동으로도 나올 만한 차이 · 추세인가'를 보는 "
    "참고 값입니다"
)
CAUSAL_NOTE = "상관 · 추세는 원인을 뜻하지 않습니다"
FORECAST_NOTE = "공식 추계가 아니라 지난 값의 추세를 늘려 계산한 참고용 예측입니다"


class _NoLib(RuntimeError):
    pass


def _stats():
    try:
        from scipy import stats
    except ImportError as e:  # 앱 이미지에 scipy 없음
        raise _NoLib("통계 검정 패키지(scipy)가 없어 계산하지 못함") from e
    return stats


def _fail(a: Frame, why: str) -> Frame:
    out = a.derive({Key(): None}, kind="number", unit="")
    out.missing = [*out.missing, why]
    return out


def _p(p: float) -> str:
    return "0.001 미만" if p < 0.001 else f"{p:.3f}"


def _p_text(p: float) -> str:
    return "p < 0.001" if p < 0.001 else f"p = {p:.3f}"


def _decide(p: float, alpha: float) -> str:
    return "기각" if p < alpha else "채택(기각하지 못함)"


def _alpha(args: dict) -> float:
    a = args.get("alpha", ALPHA)
    return float(a) if isinstance(a, int | float) and 0 < a < 0.5 else ALPHA


def _sig(v: float, n: int = 3) -> str:
    """유효숫자 n자리, 지수 표기 없이 (15,300 · 0.0123) — 기울기처럼 크기를 모르는 값"""
    if not v or not math.isfinite(v):
        return "0" if v == 0 else str(v)
    e = n - 1 - math.floor(math.log10(abs(v)))
    return f"{round(v, e):,.{max(0, e)}f}"


def _num(v: float, a: Frame) -> str:
    return units.show(v, a.kind, a.unit, a.digits)


def _vals(f: Frame) -> tuple[list[float], list[str], list[str]]:
    """묶음(지역 · 분류) 값: 합계 · 소계 칸 빼고, 시점이 여럿이면 가장 늦은 시점만"""
    notes = []
    periods = sorted({k.period for k in f.cells})
    cells = f.cells
    if len(periods) > 1:
        last = periods[-1]
        cells = {k: v for k, v in f.cells.items() if k.period == last}
        notes.append(f"시점이 여럿이라 {last} 값만 씀")
    keep = [(k, v) for k, v in sorted(cells.items()) if f.is_detail(k) and v is not None]
    names = [" · ".join(x for x in (k.region, k.label) if x) or str(k.period) for k, _ in keep]
    return [v for _, v in keep], names, notes


def _series(a: Frame) -> list[tuple[Key, list[tuple[int, float]]]]:
    """시점 줄마다 (줄 이름 칸, [(연도, 값)]) — 연 자료만 (월 자료는 연도+달/12)"""
    out = []
    for g in a.groups("period").values():
        pts = sorted((k.period, v) for k, v in g.items() if v is not None and a.is_detail(k))
        if pts:
            first = next(iter(g))
            out.append((Key(first.region, 0, first.label), pts))
    return out


def _t(p: int) -> float:
    """시점 → 연 단위 수 (월 202403 → 2024.17)"""
    return p // 100 + (p % 100 - 1) / 12 if p > 9999 else float(p)


def _name(k: Key) -> str:
    return " · ".join(x for x in (k.region, k.label) if x)


def _result(a: Frame, cells: dict, text: dict, meta: dict, **kw: Any) -> Frame:
    out = a.derive(cells, kind=kw.pop("kind", "number"), unit=kw.pop("unit", ""), **kw)
    out.text = text
    out.meta = meta
    return out


# ── 1 추세 검정 ────────────────────────────────────────────────────────────────


def trend_test(f: list[Frame], args: dict) -> Frame:
    """시점 줄마다: 선형 추세(최소제곱 기울기의 t 검정) + 맨-켄달(순위, 분포 가정 없음)
    H0: 추세 없음(기울기 0)."""
    st = _stats()
    a, alpha = f[0], _alpha(args)
    cells, text, tests = {}, {}, []
    for key, pts in _series(a):
        if len(pts) < 5:
            continue
        x = [_t(p) for p, _ in pts]
        y = [v for _, v in pts]
        lr = st.linregress(x, y)
        tau = st.kendalltau(x, y)
        df = len(pts) - 2
        tcrit = st.t.ppf(1 - alpha / 2, df)
        lo, hi = lr.slope - tcrit * lr.stderr, lr.slope + tcrit * lr.stderr
        unit = f"{a.unit}/년" if a.unit else "/년"
        k = Key(key.region, pts[-1][0], key.label)
        cells[k] = lr.pvalue
        way = "증가" if lr.slope > 0 else "감소"
        text[k] = (
            f"{pts[0][0]}~{pts[-1][0]} {len(pts)}개 시점, 기울기 {_sig(lr.slope)}{unit}"
            f" ({int((1 - alpha) * 100)}% 신뢰구간 {_sig(lo)}~{_sig(hi)}), R² {lr.rvalue**2:.2f},"
            f" t 검정 p {_p(lr.pvalue)} → '추세 없음' {_decide(lr.pvalue, alpha)}"
            f"{' (' + way + ' 추세)' if lr.pvalue < alpha else ''};"
            f" 맨-켄달 타우 {tau.statistic:.2f}, p {_p(tau.pvalue)}"
        )
        tests.append(
            {
                "name": _name(key),
                "n": len(pts),
                "slope": lr.slope,
                "slope_ci": [lo, hi],
                "unit": unit,
                "r2": lr.rvalue**2,
                "p_t": lr.pvalue,
                "tau": tau.statistic,
                "p_mk": tau.pvalue,
                "points": pts,
                "fit": [[p, lr.intercept + lr.slope * _t(p)] for p, _ in pts],
            }
        )
    if not cells:
        return _fail(a, "추세 검정: 시점이 5개 이상인 줄이 없음")
    meta = {
        "test": "trend",
        "title": "추세 검정 (선형 회귀 t 검정 · 맨-켄달)",
        "h0": "시간에 따른 추세가 없다 (기울기 0)",
        "alpha": alpha,
        # 화면 카드용: 줄이 하나면 그 p값, 여럿이면 줄마다 how 에 (12/07: p 가 비어 보임)
        "p": tests[0]["p_t"] if len(tests) == 1 else None,
        "how": "; ".join(
            f"{t['name'] or '값'} {t['points'][0][0]}~{t['points'][-1][0]}"
            f" 기울기 {_sig(t['slope'])}{t['unit']}, R² {t['r2']:.2f},"
            f" t 검정 {_p_text(t['p_t'])}, 맨-켄달 {_p_text(t['p_mk'])}"
            for t in tests
        ),
        "series": tests,
        "caveats": [
            POPULATION_NOTE,
            CAUSAL_NOTE,
            "시점끼리 값이 이어져(자기상관) p값이 작게 나올 수 있음",
        ],
        "viz": {"type": "trend_fit"},
    }
    return _result(a, cells, text, meta)


# ── 2 두 묶음 · 여러 묶음 비교 ─────────────────────────────────────────────────


def _normal(st, v: list[float]) -> float | None:
    return st.shapiro(v).pvalue if len(v) >= 3 and len(set(v)) > 1 else None


def group_test(f: list[Frame], args: dict) -> Frame:
    """묶음끼리 값이 다른가. 입력 둘: 웰치 t · 맨-휘트니 U (정규성으로 주 검정 고름),
    paired=true 면 짝(같은 지역 · 시점끼리) t · 윌콕슨. 입력 셋 이상: 분산분석 · 크루스칼-월리스.
    H0: 묶음들의 값(평균 · 분포)이 같다."""
    st = _stats()
    alpha = _alpha(args)
    a = f[0]
    names = args.get("names") if isinstance(args.get("names"), list) else []
    if args.get("paired") and len(f) == 2:
        return _paired(st, f, alpha, names)
    groups, notes = [], []
    for fr in f:
        v, _, n = _vals(fr)
        groups.append(v)
        notes += n
    labels = [str(names[i]) if i < len(names) else f"묶음 {i + 1}" for i in range(len(f))]
    if any(len(g) < 2 for g in groups):
        return _fail(a, "묶음 비교: 값이 2개 이상인 묶음이 필요")
    norm = [_normal(st, g) for g in groups]
    all_normal = all(p is None or p >= alpha for p in norm)
    desc = [
        {"name": n, "n": len(g), "mean": sum(g) / len(g), "median": _median(g),
         "sd": _sd(g), "values": g, "shapiro_p": p}
        for n, g, p in zip(labels, groups, norm, strict=True)
    ]  # fmt: skip
    if len(groups) == 2:
        x, y = groups
        wt = st.ttest_ind(x, y, equal_var=False)
        mw = st.mannwhitneyu(x, y, alternative="two-sided")
        g = _hedges(x, y)
        main = ("웰치 t 검정", wt.pvalue) if all_normal else ("맨-휘트니 U 검정", mw.pvalue)
        ci = wt.confidence_interval(1 - alpha)
        diff = desc[0]["mean"] - desc[1]["mean"]
        text = (
            f"{labels[0]} 평균 {_num(desc[0]['mean'], a)}(n={len(x)}) vs {labels[1]} 평균"
            f" {_num(desc[1]['mean'], a)}(n={len(y)}), 평균 차이 {_num(diff, a)}"
            f" ({int((1 - alpha) * 100)}% 신뢰구간 {_num(ci.low, a)}~{_num(ci.high, a)});"
            f" {main[0]} p {_p(main[1])} → '차이 없음' {_decide(main[1], alpha)};"
            f" 효과 크기(헤지스 g) {g:.2f}"
        )
        result = {
            "welch_t": wt.statistic, "welch_df": float(wt.df), "p_welch": wt.pvalue,
            "mannwhitney_u": mw.statistic, "p_mw": mw.pvalue, "hedges_g": g,
            "diff": diff, "diff_ci": [ci.low, ci.high],
        }  # fmt: skip
    else:
        an = st.f_oneway(*groups)
        kw = st.kruskal(*groups)
        lev = st.levene(*groups)
        main = (
            ("일원 분산분석", an.pvalue)
            if all_normal and lev.pvalue >= alpha
            else (
                "크루스칼-월리스 검정",
                kw.pvalue,
            )
        )
        eta2 = _eta2(groups)
        text = (
            " · ".join(f"{d['name']} 평균 {_num(d['mean'], a)}(n={d['n']})" for d in desc)
            + f"; {main[0]} p {_p(main[1])} → '묶음 간 차이 없음' {_decide(main[1], alpha)};"
            f" 효과 크기(에타제곱) {eta2:.2f}"
        )
        result = {
            "anova_f": an.statistic, "p_anova": an.pvalue, "kruskal_h": kw.statistic,
            "p_kruskal": kw.pvalue, "levene_p": lev.pvalue, "eta2": eta2,
        }  # fmt: skip
    meta = {
        "test": "groups",
        "title": f"묶음 비교 ({main[0]})",
        "h0": "묶음들의 값이 같다",
        "alpha": alpha,
        "main": main[0],
        "p": main[1],
        "groups": desc,
        "result": result,
        "normal": all_normal,
        "notes": notes,
        "caveats": [POPULATION_NOTE, _choice_note(all_normal)],
        "viz": {"type": "groups"},
    }
    return _result(a, {Key(): main[1]}, {Key(): text}, meta)


def _paired(st, f: list[Frame], alpha: float, names: list) -> Frame:
    a, b = f
    got, _ = pairs(a, b)
    rows = [(k, x, y) for k, x, y in got if x is not None and y is not None]
    if len(rows) < 3:
        return _fail(a, "짝 비교: 짝이 3개 이상 필요")
    d = [x - y for _, x, y in rows]
    pn = _normal(st, d)
    tt = st.ttest_rel([x for _, x, _ in rows], [y for _, _, y in rows])
    wil = st.wilcoxon(d) if any(d) else None
    normal = pn is None or pn >= alpha
    main = (
        ("짝 t 검정", tt.pvalue) if normal or wil is None else ("윌콕슨 부호순위 검정", wil.pvalue)
    )
    la = str(names[0]) if names else "앞 값"
    lb = str(names[1]) if len(names) > 1 else "뒤 값"
    md = sum(d) / len(d)
    ci = tt.confidence_interval(1 - alpha)
    text = (
        f"{la} − {lb} 짝 {len(d)}개, 평균 차이 {_num(md, a)}"
        f" ({int((1 - alpha) * 100)}% 신뢰구간 {_num(ci.low, a)}~{_num(ci.high, a)});"
        f" {main[0]} p {_p(main[1])} → '차이 없음' {_decide(main[1], alpha)}"
    )
    meta = {
        "test": "paired",
        "title": f"짝 비교 ({main[0]})",
        "h0": "짝끼리의 차이가 0이다",
        "alpha": alpha,
        "main": main[0],
        "p": main[1],
        "pairs": [
            [" · ".join(str(x) for x in (k.region, k.period, k.label) if x), x, y]
            for k, x, y in rows
        ],  # fmt: skip
        "mean_diff": md,
        "diff_ci": [ci.low, ci.high],
        "caveats": [POPULATION_NOTE, _choice_note(normal)],
        "viz": {"type": "paired"},
    }
    return _result(a, {Key(): main[1]}, {Key(): text}, meta)


def _choice_note(normal: bool) -> str:
    return (
        "샤피로-윌크 정규성 검정을 통과해 평균 비교(모수 검정)를 주 검정으로 씀"
        if normal
        else "정규분포로 보기 어려워 순위 기반(비모수) 검정을 주 검정으로 씀"
    )


def _median(v: list[float]) -> float:
    s = sorted(v)
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def _sd(v: list[float]) -> float:
    if len(v) < 2:
        return 0.0
    m = sum(v) / len(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))


def _hedges(x: list[float], y: list[float]) -> float:
    nx, ny = len(x), len(y)
    sp = math.sqrt(((nx - 1) * _sd(x) ** 2 + (ny - 1) * _sd(y) ** 2) / (nx + ny - 2))
    if not sp:
        return 0.0
    d = (sum(x) / nx - sum(y) / ny) / sp
    return d * (1 - 3 / (4 * (nx + ny) - 9))


def _eta2(groups: list[list[float]]) -> float:
    allv = [v for g in groups for v in g]
    m = sum(allv) / len(allv)
    sst = sum((v - m) ** 2 for v in allv)
    ssb = sum(len(g) * (sum(g) / len(g) - m) ** 2 for g in groups)
    return ssb / sst if sst else 0.0


# ── 3 정규성 ──────────────────────────────────────────────────────────────────


def normality(f: list[Frame], args: dict) -> Frame:
    """값 묶음이 정규분포로 볼 만한가: 샤피로-윌크 + 왜도 · 첨도. H0: 정규분포를 따른다."""
    st = _stats()
    a, alpha = f[0], _alpha(args)
    v, names, notes = _vals(a)
    if len(v) < 3 or len(set(v)) < 2:
        return _fail(a, "정규성 검정: 서로 다른 값이 3개 이상 필요")
    sw = st.shapiro(v)
    skew, kurt = st.skew(v), st.kurtosis(v)
    text = (
        f"값 {len(v)}개, 샤피로-윌크 W {sw.statistic:.3f}, p {_p(sw.pvalue)}"
        f" → '정규분포를 따른다' {_decide(sw.pvalue, alpha)}; 왜도 {skew:.2f}, 첨도 {kurt:.2f}"
    )
    osm, osr = st.probplot(v, fit=False)
    meta = {
        "test": "normality",
        "title": "정규성 검정 (샤피로-윌크)",
        "h0": "값들이 정규분포를 따른다",
        "alpha": alpha,
        "p": sw.pvalue,
        "w": sw.statistic,
        "skew": skew,
        "kurtosis": kurt,
        "values": v,
        "names": names,
        "qq": [[float(t), float(s)] for t, s in zip(osm, osr, strict=True)],
        "notes": notes,
        "caveats": ["값이 적으면(20개 미만) 정규성 검정의 힘이 약함"],
        "viz": {"type": "histogram"},
    }
    return _result(a, {Key(): sw.pvalue}, {Key(): text}, meta)


# ── 4 상관 검정 ────────────────────────────────────────────────────────────────


def correlation_test(f: list[Frame], args: dict) -> Frame:
    """두 값의 상관 (같은 지역 · 시점끼리 짝): 피어슨 r(+신뢰구간) · 스피어만 rho. H0: 상관 0."""
    st = _stats()
    a, b = f
    alpha = _alpha(args)
    got, _ = pairs(a, b)
    rows = [(k, x, y) for k, x, y in got if x is not None and y is not None]
    rows = [r for r in rows if a.is_detail(r[0])]
    if len(rows) < 4:
        return _fail(a, "상관 검정: 짝이 4개 이상 필요")
    x = [r[1] for r in rows]
    y = [r[2] for r in rows]
    pr = st.pearsonr(x, y)
    sp = st.spearmanr(x, y)
    ci = pr.confidence_interval(1 - alpha)
    over_time = len({r[0].period for r in rows}) > 1 and len({r[0].region for r in rows}) == 1
    text = (
        f"짝 {len(rows)}개, 피어슨 r {pr.statistic:.2f} ({int((1 - alpha) * 100)}% 신뢰구간"
        f" {ci.low:.2f}~{ci.high:.2f}), p {_p(pr.pvalue)}"
        f" → '상관 없음' {_decide(pr.pvalue, alpha)};"
        f" 스피어만 rho {sp.statistic:.2f}, p {_p(sp.pvalue)}"
    )
    lr = st.linregress(x, y)
    caveats = [CAUSAL_NOTE, POPULATION_NOTE]
    if over_time:
        caveats.append("두 값이 모두 시간에 따라 변하면 관계가 없어도 상관이 크게 나올 수 있음")
    meta = {
        "test": "correlation",
        "title": "상관 검정 (피어슨 · 스피어만)",
        "h0": "두 값 사이에 상관이 없다",
        "alpha": alpha,
        "p": pr.pvalue,
        "r": pr.statistic,
        "r_ci": [ci.low, ci.high],
        "rho": sp.statistic,
        "p_spearman": sp.pvalue,
        "points": [[_point_name(k, rows), xx, yy] for k, xx, yy in rows],
        "axes": [str(n) for n in (args.get("names") or [])][:2],
        "fit": {"slope": lr.slope, "intercept": lr.intercept},
        "caveats": caveats,
        "viz": {"type": "scatter"},
    }
    return _result(a, {Key(): pr.pvalue}, {Key(): text}, meta)


def _point_name(k: Key, rows: list) -> str:
    """짝 점 이름: 모든 점이 같은 시점이면 시점은 빼고 지역 · 분류만"""
    one_period = len({r[0].period for r in rows}) == 1
    parts = (k.region, None if one_period else k.period, k.label)
    return " · ".join(str(z) for z in parts if z)


# ── 5 독립성 (카이제곱) ────────────────────────────────────────────────────────


def chi_square(f: list[Frame], args: dict) -> Frame:
    """건수 분포가 묶음마다 다른가 (교차표 독립성). 입력 하나면 달라지는 축 두 개로 표를 만들고,
    입력이 여럿이면 입력마다 한 줄(같은 칸 이름끼리 열). H0: 두 분류가 서로 독립이다."""
    st = _stats()
    a, alpha = f[0], _alpha(args)
    names = args.get("names") if isinstance(args.get("names"), list) else []
    if len(f) == 1:
        dims = [d for d in a.varying() if d != "period"] or a.varying()
        if len(dims) != 2:
            return _fail(a, "카이제곱: 입력 하나면 달라지는 축이 정확히 두 개여야 함")
        r_dim, c_dim = dims
        rows = sorted({k.get(r_dim) for k in a.cells if a.is_detail(k)})
        cols = sorted({k.get(c_dim) for k in a.cells if a.is_detail(k)})
        lookup = {(k.get(r_dim), k.get(c_dim)): v for k, v in a.cells.items() if a.is_detail(k)}
        table = [[lookup.get((r, c)) for c in cols] for r in rows]
        row_names = [str(r) for r in rows]
    else:
        col_dim = next((d for d in f[0].varying() if d != "period"), "label")
        cols = sorted({k.get(col_dim) for fr in f for k in fr.cells if fr.is_detail(k)})
        table, row_names = [], []
        for i, fr in enumerate(f):
            lk = {k.get(col_dim): v for k, v in fr.cells.items() if fr.is_detail(k)}
            table.append([lk.get(c) for c in cols])
            row_names.append(str(names[i]) if i < len(names) else f"묶음 {i + 1}")
    # 값이 빈 열(비공개 X 등)은 빼고, 뺀 것을 밝힌다 (자료가 말해 주는 것만 — 값을 채우지 않음)
    keep = [j for j in range(len(cols)) if all(r[j] is not None for r in table)]
    dropped = [str(cols[j]) for j in range(len(cols)) if j not in keep]
    table = [[r[j] for j in keep] for r in table]
    cols = [cols[j] for j in keep]
    if len(table) < 2 or len(cols) < 2:
        return _fail(
            a,
            f"카이제곱: 교차표가 {len(table)}×{len(cols)} — 2×2 이상 필요"
            " (입력마다 분류 칸이 여러 개여야 함)",
        )
    res = st.chi2_contingency(table)
    n = sum(sum(r) for r in table)
    v = math.sqrt(res.statistic / (n * (min(len(table), len(cols)) - 1))) if n else 0.0
    text = (
        f"{len(table)}×{len(cols)} 교차표(총 {n:,.0f}), 카이제곱 {res.statistic:,.1f},"
        f" 자유도 {res.dof}, p {_p(res.pvalue)} → '서로 독립' {_decide(res.pvalue, alpha)};"
        f" 효과 크기(크라메르 V) {v:.3f}"
    )
    meta = {
        "test": "chi_square",
        "title": "독립성 검정 (카이제곱)",
        "h0": "두 분류가 서로 독립이다 (묶음마다 분포가 같다)",
        "alpha": alpha,
        "p": res.pvalue,
        "chi2": res.statistic,
        "dof": res.dof,
        "cramers_v": v,
        "rows": row_names,
        "cols": [str(c) for c in cols],
        "table": table,
        "dropped": dropped,
        "notes": [f"값이 비어 뺀 분류: {', '.join(dropped)}"] if dropped else [],
        "caveats": [
            POPULATION_NOTE,
            "건수가 아주 크면 아주 작은 차이도 p값이 0에 가까워짐 — 크라메르 V(0.1 작음 · 0.3 중간"
            " · 0.5 큼)로 차이의 크기를 함께 볼 것",
        ],
        "viz": {"type": "stacked_share"},
    }
    return _result(a, {Key(): res.pvalue}, {Key(): text}, meta)


# ── 6 구조 변화 (차우 검정) ────────────────────────────────────────────────────


def structural_break(f: list[Frame], args: dict) -> Frame:
    """기준 시점(at) 앞뒤로 추세가 바뀌었나: 차우 검정 (앞 · 뒤 따로 맞춘 직선 vs 하나의 직선).
    H0: 기준 시점 앞뒤의 추세(수준 · 기울기)가 같다."""
    st = _stats()
    a, alpha = f[0], _alpha(args)
    at = args.get("at")
    if not isinstance(at, int):
        return _fail(a, "구조 변화: 기준 시점 at(연도) 필요")
    cells, text, out = {}, {}, []
    for key, pts in _series(a):
        before = [(t, v) for t, v in pts if t < at]
        after = [(t, v) for t, v in pts if t >= at]
        if len(before) < 3 or len(after) < 3:
            continue
        rss_all = _rss(pts)
        rss_sep = _rss(before) + _rss(after)
        k, n = 2, len(pts)
        fstat = ((rss_all - rss_sep) / k) / (rss_sep / (n - 2 * k)) if rss_sep else float("inf")
        p = float(st.f.sf(fstat, k, n - 2 * k))
        sb, sa = _fit(before)[0], _fit(after)[0]
        unit = f"{a.unit}/년" if a.unit else "/년"
        kk = Key(key.region, pts[-1][0], key.label)
        cells[kk] = p
        text[kk] = (
            f"{at} 앞 {len(before)}개 시점 기울기 {_sig(sb)}{unit}, {at}부터 {len(after)}개 시점"
            f" 기울기 {_sig(sa)}{unit}; 차우 검정 F {fstat:.2f}, p {_p(p)}"
            f" → '추세 변화 없음' {_decide(p, alpha)}"
        )
        out.append({"name": _name(key), "at": at, "slope_before": sb, "slope_after": sa,
                    "f": fstat, "p": p, "points": pts,
                    "fit_before": [[t, _fit(before)[1] + sb * _t(t)] for t, _ in before],
                    "fit_after": [[t, _fit(after)[1] + sa * _t(t)] for t, _ in after]})  # fmt: skip
    if not cells:
        return _fail(a, f"구조 변화: {at} 앞뒤로 시점이 3개 이상씩 있는 줄이 없음")
    meta = {
        "test": "structural_break",
        "title": f"구조 변화 검정 (차우, 기준 {at})",
        "h0": "기준 시점 앞뒤의 추세가 같다",
        "alpha": alpha,
        "p": out[0]["p"] if len(out) == 1 else None,
        "how": "; ".join(
            f"{x['name'] or '값'} {at} 앞 기울기 {_sig(x['slope_before'])} → {at}부터"
            f" {_sig(x['slope_after'])}, 차우 F {x['f']:.2f}, {_p_text(x['p'])}"
            for x in out
        ),
        "series": out,
        "caveats": [POPULATION_NOTE, CAUSAL_NOTE, "기준 시점의 사건이 변화의 원인이라는 뜻은 아님"],
        "viz": {"type": "break_fit"},
    }
    return _result(a, cells, text, meta)


def _fit(pts: list[tuple[int, float]]) -> tuple[float, float]:
    """최소제곱 (기울기, 절편)"""
    x = [_t(p) for p, _ in pts]
    y = [v for _, v in pts]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    den = sum((xi - mx) ** 2 for xi in x)
    b = sum((xi - mx) * (yi - my) for xi, yi in zip(x, y, strict=True)) / den if den else 0.0
    return b, my - b * mx


def _rss(pts: list[tuple[int, float]]) -> float:
    b, c = _fit(pts)
    return sum((v - (c + b * _t(p))) ** 2 for p, v in pts)


# ── 8 율 비교 (포아송) ─────────────────────────────────────────────────────────


def rate_test(f: list[Frame], args: dict) -> Frame:
    """지역 · 분류마다 '사건 수 ÷ 인구' 율이 같은가 (조출생률 · 조사망률처럼 건수와 인구가 있는 율).
    입력: [사건 수, 인구] (같은 지역 · 분류끼리 짝). 둘이면 조건부 이항(정확) 검정과 율비 신뢰구간,
    셋 이상이면 포아송 동질성 카이제곱. H0: 묶음들의 율이 같다."""
    st = _stats()
    ev, pop = f
    alpha = _alpha(args)
    scale = float(args.get("scale") or 1000)
    got, _ = pairs(ev, pop)
    rows = [(k, x, n) for k, x, n in got if x is not None and n and ev.is_detail(k)]
    if len(rows) < 2:
        return _fail(ev, "율 비교: 사건 수와 인구가 짝지어진 묶음이 2개 이상 필요")
    names = [_point_name(k, rows) or str(k.period) for k, _, _ in rows]
    rates = [x / n * scale for _, x, n in rows]
    unit = units.ratio_unit(scale) if scale in (100, 1000) else f"{int(scale):,}명당"
    if len(rows) == 2:
        (_, x1, n1), (_, x2, n2) = rows
        bt = st.binomtest(int(round(x1)), int(round(x1 + x2)), n1 / (n1 + n2))
        rr = (x1 / n1) / (x2 / n2) if x2 else float("inf")
        se = math.sqrt(1 / x1 + 1 / x2) if x1 and x2 else float("inf")
        z = st.norm.ppf(1 - alpha / 2)
        lo, hi = rr * math.exp(-z * se), rr * math.exp(z * se)
        p, test = bt.pvalue, "정확 조건부 이항 검정"
        extra = f", 율비 {rr:.3f} ({int((1 - alpha) * 100)}% 신뢰구간 {lo:.3f}~{hi:.3f})"
        result = {"rate_ratio": rr, "rr_ci": [lo, hi]}
    else:
        total_rate = sum(x for _, x, _ in rows) / sum(n for _, _, n in rows)
        exp = [n * total_rate for _, _, n in rows]
        chi = sum((x - e) ** 2 / e for (_, x, _), e in zip(rows, exp, strict=True))
        p = float(st.chi2.sf(chi, len(rows) - 1))
        test, extra = "포아송 동질성 카이제곱", f", 카이제곱 {chi:,.1f} (자유도 {len(rows) - 1})"
        result = {"chi2": chi, "dof": len(rows) - 1}
    text = (
        " · ".join(f"{nm} {r:,.2f}{unit}" for nm, r in zip(names, rates, strict=True))
        + f"; {test} p {_p(p)} → '율이 같다' {_decide(p, alpha)}{extra}"
    )
    meta = {
        "test": "rate",
        "title": f"율 비교 ({test})",
        "h0": "묶음들의 율(사건 수 ÷ 인구)이 같다",
        "alpha": alpha,
        "p": p,
        "groups": [
            {
                "name": nm,
                "n": 1,
                "mean": r,
                "median": r,
                "sd": 0.0,
                "values": [r],
                "shapiro_p": None,
            }
            for nm, r in zip(names, rates, strict=True)
        ],  # fmt: skip
        "result": result,
        "caveats": [
            "사건이 서로 따로 일어난다고 보는 근사(포아송) — 연령 구조 차이는 보정하지 않음"
            " (연령 표준화율이 아님)",
            POPULATION_NOTE,
        ],
        "viz": {"type": "groups"},
    }
    return _result(ev, {Key(): p}, {Key(): text}, meta)


# ── 7 예측 ────────────────────────────────────────────────────────────────────

MIN_POINTS = 6


def forecast(f: list[Frame], args: dict) -> Frame:
    """연 자료 줄을 to_year(사용자가 말한 연도) 또는 ahead(N년 뒤)까지 늘린다.
    모형 후보: 직선 · 로그 직선(일정 비율 증감) · 감쇠 추세 지수평활(홀트). 마지막 몇 해를 가려 두고
    맞혀 보는 시험(백테스트)에서 오차가 가장 작은 모형을 고른다. 예측구간은 고른 모형의 것."""
    _stats()  # scipy 있는지 먼저
    a, alpha = f[0], _alpha(args)
    cells, text, out = {}, {}, []
    for key, pts in _series(a):
        if any(p > 9999 for p, _ in pts):
            return _fail(a, "예측: 지금은 연 자료만 (월 자료 예측은 아직 없음)")
        if len(pts) < MIN_POINTS:
            continue
        last = pts[-1][0]
        to = args.get("to_year") or (last + int(args.get("ahead") or 0))
        if not isinstance(to, int) or to <= last:
            return _fail(a, f"예측: 목표 연도가 마지막 자료 연도({last})보다 뒤여야 함")
        if to - last > max(10, len(pts)):
            return _fail(
                a, f"예측: 자료 {len(pts)}개 시점으로 {to - last}년 뒤는 너무 멀어 내지 않음"
            )
        years = list(range(last + 1, to + 1))
        best = _pick_model(pts, a.kind)
        fc = _MODELS[best["model"]](pts, years, alpha)
        off = _last_off_trend(pts)
        for yr, m, lo, hi in fc:
            k = Key(key.region, yr, key.label)
            cells[k] = m
            text[k] = (
                f"예측 {_num(m, a)} ({int((1 - alpha) * 100)}% 예측구간"
                f" {_num(lo, a)}~{_num(hi, a)})"
            )
        out.append(
            {
                "name": _name(key),
                "model": best["model"],
                "model_ko": MODEL_KO[best["model"]],
                "backtest": best["scores"],
                "mape": best["scores"][best["model"]],
                "holdout": best["holdout"],
                "history": pts,
                "forecast": [[yr, m, lo, hi] for yr, m, lo, hi in fc],
                "n": len(pts),
                "last_off_trend": off,
            }
        )
    if not cells:
        return _fail(a, f"예측: 시점이 {MIN_POINTS}개 이상인 연 자료 줄이 없음")
    first = out[0]
    meta = {
        "test": "forecast",
        "title": f"추세 예측 ({first['model_ko']})",
        "alpha": alpha,
        "series": out,
        "how": (
            f"지난 {first['n']}개 시점으로 모형 3개(직선 · 일정 비율 · 감쇠 추세 지수평활)를"
            " 맞추고,"
            f" 마지막 {first['holdout']}개 시점을 가려 맞혀 보는 시험에서"
            " 오차가 가장 작은 모형을 씀"
            f" (평균 오차율 {first['mape']:.1f}%)"
        ),
        "caveats": [
            FORECAST_NOTE,
            "정책 · 인구 구조 변화 같은 앞으로의 일은 반영하지 못함",
            "멀리 갈수록 예측구간이 넓어짐 — 구간 안 어디든 나올 수 있다는 뜻",
            *(
                [
                    "최근 값이 지난 추세에서 크게 벗어나 있어(추세가 바뀌는 중일 수 있음)"
                    " 예측이 특히 불확실함: "
                    + ", ".join(s["name"] or "값" for s in out if s["last_off_trend"])
                ]
                if any(s["last_off_trend"] for s in out)
                else []
            ),
        ],
        "viz": {"type": "forecast"},
    }
    return _result(a, cells, text, meta, kind=a.kind, unit=a.unit, digits=a.digits)


def _last_off_trend(pts: list[tuple[int, float]]) -> bool:
    """마지막 2개 시점 중 하나라도 앞선 시점들로 맞춘 직선에서 잔차 표준편차의 2배 넘게 벗어났나"""
    head = pts[:-2]
    if len(head) < 4:
        return False
    b, c = _fit(head)
    resid = [v - (c + b * _t(p)) for p, v in head]
    sd = math.sqrt(sum(r * r for r in resid) / (len(resid) - 2))
    return bool(sd) and any(abs(v - (c + b * _t(p))) > 2 * sd for p, v in pts[-2:])


MODEL_KO = {"linear": "직선 추세", "log_linear": "일정 비율 증감", "holt": "감쇠 추세 지수평활"}


def _pick_model(pts: list[tuple[int, float]], kind: str) -> dict:
    h = max(2, min(5, len(pts) // 4))
    train, test = pts[:-h], pts[-h:]
    scores = {}
    for name, fn in _MODELS.items():
        if name == "log_linear" and any(v <= 0 for _, v in pts):
            continue
        try:
            fc = fn(train, [y for y, _ in test], ALPHA)
        except Exception:  # noqa: BLE001 — 모형이 안 맞으면 후보에서 뺀다
            continue
        errs = [
            abs(m - v) / abs(v) * 100 for (_, m, _, _), (_, v) in zip(fc, test, strict=True) if v
        ]
        if errs:
            scores[name] = sum(errs) / len(errs)
    model = min(scores, key=scores.get) if scores else "linear"
    return {"model": model, "scores": scores or {"linear": float("nan")}, "holdout": h}


def _ols_forecast(pts, years, alpha, log=False):
    st = _stats()
    x = [_t(p) for p, _ in pts]
    y = [math.log(v) if log else v for _, v in pts]
    n = len(x)
    b, c = _fit(list(zip([p for p, _ in pts], y, strict=True)))
    resid = [yi - (c + b * xi) for xi, yi in zip(x, y, strict=True)]
    s = math.sqrt(sum(r * r for r in resid) / (n - 2)) if n > 2 else 0.0
    mx = sum(x) / n
    sxx = sum((xi - mx) ** 2 for xi in x)
    tq = st.t.ppf(1 - alpha / 2, n - 2)
    out = []
    for yr in years:
        x0 = float(yr)
        m = c + b * x0
        se = s * math.sqrt(1 + 1 / n + (x0 - mx) ** 2 / sxx) if sxx else s
        lo, hi = m - tq * se, m + tq * se
        if log:
            m, lo, hi = math.exp(m), math.exp(lo), math.exp(hi)
        out.append((yr, m, lo, hi))
    return out


def _linear(pts, years, alpha):
    return _ols_forecast(pts, years, alpha)


def _log_linear(pts, years, alpha):
    return _ols_forecast(pts, years, alpha, log=True)


def _holt(pts, years, alpha):
    try:
        from statsmodels.tsa.exponential_smoothing.ets import ETSModel
    except ImportError as e:
        raise _NoLib("statsmodels 없음") from e
    import warnings

    if (
        len({b - a for (a, _), (b, _) in zip(pts, pts[1:], strict=False)}) != 1
        or pts[1][0] - pts[0][0] != 1
    ):
        raise ValueError("해마다 있는 자료에만 지수평활")
    import pandas as pd

    y = pd.Series([float(v) for _, v in pts])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        res = ETSModel(y, error="add", trend="add", damped_trend=True).fit(disp=False)
        steps = years[-1] - pts[-1][0]
        pred = res.get_prediction(start=len(y), end=len(y) + steps - 1)
        frame = pred.summary_frame(alpha=alpha)
    out = []
    for yr in years:
        i = yr - pts[-1][0] - 1
        row = frame.iloc[i]
        out.append((yr, float(row["mean"]), float(row["pi_lower"]), float(row["pi_upper"])))
    return out


_MODELS = {"linear": _linear, "log_linear": _log_linear, "holt": _holt}


def _guarded(fn):
    """패키지 없음 · 계산 실패는 Frame '못 냄'으로 (run 이 잡는 예외 밖의 것도)"""

    def wrap(f: list[Frame], args: dict) -> Frame:
        try:
            return fn(f, args)
        except _NoLib as e:
            return _fail(f[0], str(e))

    wrap.__name__ = fn.__name__
    return wrap


OPS = {
    name: _guarded(fn)
    for name, fn in {
        "trend_test": trend_test,
        "group_test": group_test,
        "normality": normality,
        "correlation_test": correlation_test,
        "chi_square": chi_square,
        "structural_break": structural_break,
        "rate_test": rate_test,
        "forecast": forecast,
    }.items()
}
