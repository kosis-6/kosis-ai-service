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
import re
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
# 대립가설 (12/07 세진: 답 맨 위에 H0 · H1 을 크게) — 검정마다 귀무가설의 반대를 코드가 정해 둔다
H1 = {
    "trend": "시간에 따른 추세가 있다 (기울기 ≠ 0)",
    "slope_compare": "두 값의 연간 변화 크기가 다르다",
    "groups": "묶음들의 값이 다르다",
    "paired": "짝끼리의 차이가 0이 아니다",
    "normality": "값들이 정규분포를 따르지 않는다",
    "distribution_fit": "구간별 건수의 분포가 정규분포 모양이 아니다",
    "correlation": "두 값 사이에 상관이 있다",
    "chi_square": "두 분류가 서로 독립이 아니다 (묶음마다 분포가 다르다)",
    "structural_break": "기준 시점 앞뒤의 추세가 다르다",
    "rate": "두 율이 다르다",
}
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


def slope_compare(f: list[Frame], args: dict) -> Frame:
    """두 시점 줄의 연간 변화 속도(기울기의 크기)가 다른가 (12/07 세진: '출생 감소와 사망 증가 중
    어느 쪽이 인구 변화에 더 영향'). 두 줄에서 같은 시점만 쓰고, 기울기마다 최소제곱 + 표준오차.
    H0: 두 줄의 연간 변화 크기가 같다 (|기울기1| = |기울기2|).
    z = (|b1| − |b2|) / √(se1² + se2²)."""
    st = _stats()
    alpha = _alpha(args)
    rows = []
    for frame in f[:2]:
        got = _series(frame)
        if not got:
            return _fail(f[0], "기울기 비교: 시점 줄이 없음")
        rows.append((frame, got[0]))
    common = sorted({p for p, _ in rows[0][1][1]} & {p for p, _ in rows[1][1][1]})
    if len(common) < 5:
        return _fail(f[0], f"기울기 비교: 두 줄에 같은 시점이 5개 이상 필요 (지금 {len(common)}개)")
    names = args.get("names") if isinstance(args.get("names"), list) else []
    fits = []
    for i, (frame, (key, pts)) in enumerate(rows):
        val = dict(pts)
        x = [_t(p) for p in common]
        y = [val[p] for p in common]
        lr = st.linregress(x, y)
        fits.append(
            {
                "name": (names[i] if i < len(names) else "") or _name(key) or f"값{i + 1}",
                "slope": lr.slope,
                "se": lr.stderr,
                "r2": lr.rvalue**2,
                "unit": f"{frame.unit}/년" if frame.unit else "/년",
                "points": [[p, val[p]] for p in common],
                "fit": [[p, lr.intercept + lr.slope * _t(p)] for p in common],
            }
        )
    a, b = fits
    se = math.sqrt(a["se"] ** 2 + b["se"] ** 2)
    diff = abs(a["slope"]) - abs(b["slope"])
    z = diff / se if se else math.inf
    p = float(2 * st.norm.sf(abs(z)))
    zc = st.norm.ppf(1 - alpha / 2)
    lo, hi = diff - zc * se, diff + zc * se
    big = a if abs(a["slope"]) >= abs(b["slope"]) else b
    small = b if big is a else a
    times = abs(big["slope"]) / abs(small["slope"]) if small["slope"] else math.inf
    text = (
        f"{common[0]}~{common[-1]} ({len(common)}개 시점) 연간 변화: {a['name']} {_sig(a['slope'])}"
        f"{a['unit']}, {b['name']} {_sig(b['slope'])}{b['unit']}; 크기 차이 {_sig(diff)}"
        f" (95% 신뢰구간 {_sig(lo)}~{_sig(hi)}), {_p_text(p)}"
        f" → '변화 크기가 같다' {_decide(p, alpha)};"
        f" {big['name']} 쪽이 약 {times:.1f}배"
    )
    meta = {
        "test": "slope_compare",
        "title": "변화 속도 비교 (기울기 크기 검정)",
        "h0": "두 값의 연간 변화 크기(기울기의 크기)가 같다",
        "alpha": alpha,
        "p": p,
        "how": text,
        "series": fits,
        "caveats": [
            POPULATION_NOTE,
            "시점끼리 값이 이어져(자기상관) 표준오차가 작게 잡혀 p값이 작게 나올 수 있음",
            "변화 크기는 늘어난 쪽 · 줄어든 쪽 방향과 상관없이 크기만 비교함",
            CAUSAL_NOTE,
        ],
        "viz": {"type": "slope_compare"},
    }
    return _result(f[0], {Key(): p}, {Key(): text}, meta)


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


# ── 3-2 분포 모양 (도수분포의 정규 적합도) ─────────────────────────────────────────
# '서울 인구가 정규분포인가' = 연령별 인구(나이 구간 → 사람 수)가 종 모양인가 (12/07 세진).
# normality 는 값들(구별 인구 25개 등)의 퍼짐을 보고, 이것은 구간별 건수를 도수분포로 본다.

_BIN = re.compile(
    r"(\d+)\s*(?:세|살)?\s*(?:(?:~|-|–|부터)\s*(\d+))?\s*(?:세|살)?\s*(이상|이하|미만)?"
)
BIG_N = 10_000  # 건수가 이만큼 넘으면 p 는 거의 늘 0 — 크기(겹침 · w)로 판단하라고 알린다


def _bin(label: str) -> tuple[float, float | None, str] | None:
    """구간 이름 → (아래, 위(없으면 None), 꼴). '0세' · '5 - 9세' · '15~19세' · '100세 이상'.
    꼴: one(한 값) · range(범위) · open(… 이상) · under(… 미만 · 이하)"""
    m = _BIN.search(label or "")
    if not m:
        return None
    lo, hi, tail = float(m.group(1)), m.group(2), m.group(3)
    if tail == "이상":
        return lo, None, "open"
    if tail in ("미만", "이하"):
        return 0.0, lo + (1 if tail == "이하" else 0), "under"
    if hi is not None:
        return lo, float(hi) + 1, "range"  # 15~19세 = [15, 20)
    return lo, lo + 1, "one"


def _bins(cells: dict[Key, float], a: Frame) -> tuple[list[list[float]], list[str]] | None:
    """칸 → [[아래, 위, 건수]] (겹치지 않게, 아래 순). 열린 끝 구간은 앞 구간 너비로 닫고 알린다"""
    notes: list[str] = []
    parsed, skipped = [], []
    for k, v in cells.items():
        if v is None or not a.is_detail(k):
            continue
        b = _bin(k.label)
        if b is None:  # '계' · '연령미상'처럼 구간이 아닌 칸
            skipped.append(k.label)
            continue
        parsed.append((b, float(v), k.label))
    if len(parsed) < 5:
        return None
    if skipped:
        notes.append(f"구간이 아닌 칸은 뺌: {', '.join(skipped[:5])}")
    # 1세별과 5세별이 함께 있으면 겹친다 → 가장 많은 꼴(너비)만 남긴다
    widths: dict[float, int] = {}
    for (lo, hi, _), _, _ in parsed:
        if hi is not None:
            widths[hi - lo] = widths.get(hi - lo, 0) + 1
    w = max(widths, key=widths.get) if widths else 1.0
    keep = [p for p in parsed if p[0][1] is None or p[0][1] - p[0][0] == w]
    if len(keep) < len(parsed):
        notes.append(
            f"너비가 다른 구간(겹치는 묶음) {len(parsed) - len(keep)}개는 빼고 {w:g} 너비 구간만 씀"
        )
    keep.sort(key=lambda p: p[0][0])
    out = []
    for (lo, hi, _), v, label in keep:
        if out and lo < out[-1][1]:
            return None  # 여전히 겹침 — 이 연산으로 볼 수 없음
        if hi is None:
            hi = lo + w
            notes.append(f"'{label}'은 끝이 열린 구간이라 {w:g} 너비로 보고 계산함")
        out.append([lo, hi, v])
    return out, notes


def _peaks(bins: list[list[float]]) -> list[float]:
    """봉우리 위치 (구간 가운데). 너비당 건수를 이웃 구간과 고르게(약 5 단위) 한 뒤, 앞뒤
    약 10 단위 안에서 가장 높고 가장 높은 봉우리의 40% 이상인 곳. 정규분포는 봉우리가 하나"""
    dens = [c / (hi - lo) for lo, hi, c in bins]
    width = bins[0][1] - bins[0][0] or 1
    k = max(1, round(2 / width))  # 1세 구간이면 앞뒤 2칸(5세 폭)
    smooth = [
        sum(dens[max(0, i - k) : i + k + 1]) / len(dens[max(0, i - k) : i + k + 1])
        for i in range(len(dens))
    ]
    top = max(smooth)
    r = max(1, round(10 / width))
    out = []
    for i, v in enumerate(smooth):
        near = smooth[max(0, i - r) : i + r + 1]
        if v >= 0.4 * top and v == max(near) and (not out or i - out[-1] > r):
            out.append(i)
    return [round((bins[i][0] + bins[i][1]) / 2 - 0.5 * (width == 1)) for i in out]


def distribution_fit(f: list[Frame], args: dict) -> Frame:
    """순서 있는 구간별 건수(나이별 인구 등)의 분포가 정규분포 모양인가.
    건수로 가중한 평균 · 표준편차의 정규분포와 비교:
    카이제곱 적합도 + 효과 크기 w(코언) + 겹침 비율.
    H0: 분포가 정규분포 모양이다."""
    st = _stats()
    a, alpha = f[0], _alpha(args)
    periods = sorted({k.period for k in a.cells})
    cells, notes = a.cells, []
    if len(periods) > 1:
        cells = {k: v for k, v in cells.items() if k.period == periods[-1]}
        notes.append(f"시점이 여럿이라 {periods[-1]} 값만 씀")
    regions = sorted({k.region for k in cells})
    if len(regions) > 1:
        cells = {k: v for k, v in cells.items() if k.region == regions[0]}
        notes.append(f"지역이 여럿이라 {regions[0]} 만 봄")
    got = _bins(cells, a)
    if got is None:
        return _fail(a, "분포 모양: 순서 있는 구간 칸(0세 · 5~9세 · 100세 이상 등)이 5개 이상 필요")
    bins, more = got
    notes += more
    n = sum(c for _, _, c in bins)
    if n <= 0:
        return _fail(a, "분포 모양: 건수 합이 0")
    mids = [(lo + hi) / 2 for lo, hi, _ in bins]
    mean = sum(m * c for m, (_, _, c) in zip(mids, bins, strict=True)) / n
    var = sum(c * (m - mean) ** 2 for m, (_, _, c) in zip(mids, bins, strict=True)) / n
    sd = math.sqrt(var)
    if not sd:
        return _fail(a, "분포 모양: 모든 건수가 한 구간에 있음")
    skew = sum(c * ((m - mean) / sd) ** 3 for m, (_, _, c) in zip(mids, bins, strict=True)) / n
    kurt = sum(c * ((m - mean) / sd) ** 4 for m, (_, _, c) in zip(mids, bins, strict=True)) / n - 3
    # 정규분포라면 구간마다 몇 건인가 — 양 끝 구간이 정규분포의 꼬리까지 받는다
    cdf = [0.0] + [st.norm.cdf((hi - mean) / sd) for _, hi, _ in bins[:-1]] + [1.0]
    expected = [n * (cdf[i + 1] - cdf[i]) for i in range(len(bins))]
    obs = [c for _, _, c in bins]
    chi2 = sum((o - e) ** 2 / e for o, e in zip(obs, expected, strict=True) if e > 0)
    dof = max(1, len(bins) - 3)  # 구간 수 − 1 − 추정한 모수 2개
    p = float(st.chi2.sf(chi2, dof))
    w = math.sqrt(chi2 / n)  # 코언 w: 0.1 작음 · 0.3 중간 · 0.5 큼
    overlap = sum(min(o, e) for o, e in zip(obs, expected, strict=True)) / n
    size = "작음" if w < 0.1 else "중간" if w < 0.3 else "큼" if w < 0.5 else "매우 큼"
    unit = a.unit or ""
    peaks = _peaks(bins)
    text = (
        f"구간 {len(bins)}개 · 합 {n:,.0f}{unit}, 가중 평균 {_sig(mean)} · 표준편차 {_sig(sd)}, "
        f"왜도 {skew:.2f} · 첨도 {kurt:.2f}, 봉우리 {len(peaks)}개"
        f"({' · '.join(f'{x:g} 근처' for x in peaks)}); 정규분포와 겹침 {overlap * 100:.1f}%, "
        f"카이제곱 적합도 {_p_text(p)} → '정규분포 모양' {_decide(p, alpha)}, "
        f"어긋남 크기 w {w:.2f}({size})"
    )
    caveats = [
        "겹침 비율은 실제 분포와 같은 평균 · 표준편차의 정규분포가 겹치는 정도(100%면 똑같음)",
        "왜도: 0이면 좌우 대칭, 음수면 왼쪽(작은 값) 꼬리가 김",
        "첨도: 0이면 정규분포만큼 뾰족, 음수면 더 평평(봉우리가 넓거나 여럿)",
    ]
    if n > BIG_N:
        caveats.insert(
            0,
            f"건수가 {n:,.0f}{unit}로 매우 커서 아주 작은 어긋남도 p값이 거의 0이 됨 — "
            "정규분포 모양인지는 겹침 비율 · 어긋남 크기(w)로 판단할 것",
        )
    meta = {
        "test": "distribution_fit",
        "title": "분포 모양 검정 (정규분포 적합도)",
        "h0": "구간별 건수의 분포가 정규분포 모양이다",
        "alpha": alpha,
        "p": p,
        "how": text,
        "n": n,
        "mean": mean,
        "sd": sd,
        "skew": skew,
        "kurtosis": kurt,
        "overlap": overlap,
        "peaks": peaks,
        "w": w,
        "bins": [[lo, hi, c, e] for (lo, hi, c), e in zip(bins, expected, strict=True)],
        "unit": unit,
        "notes": notes,
        "caveats": caveats,
        "viz": {"type": "dist_fit"},
    }
    return _result(a, {Key(): p}, {Key(): text}, meta)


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
    for frame, name in ((a, "첫째"), (b, "둘째")):
        if len(frame.cells) == 1:  # 값 하나를 모든 짝에 붙인 것 (12/07: change 결과를 넣어 nan)
            return _fail(
                a,
                f"상관 검정: {name} 값이 하나뿐이라 짝마다 같은 값이 붙음"
                " — 해마다의 값 · 증감 줄이 필요",
            )
    x = [r[1] for r in rows]
    y = [r[2] for r in rows]
    for vals, name in ((x, "첫째"), (y, "둘째")):
        if len(set(vals)) < 2:
            return _fail(a, f"상관 검정: {name} 값이 모두 같아 상관을 계산할 수 없음")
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
        caveats.append(
            "두 값이 모두 시간에 따라 늘거나 줄기만 하면 서로 관계가 없어도"
            " 상관이 크게 나옴(허위 상관)"
            " — 영향을 보려면 수 자체보다 해마다의 증감끼리 비교할 것"
        )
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
            out = fn(f, args)
        except _NoLib as e:
            return _fail(f[0], str(e))
        p = (out.meta or {}).get("p")
        if isinstance(p, float) and math.isnan(
            p
        ):  # 값이 모두 같음 등 — nan 을 판정으로 쓰지 않게 (12/07)
            return _fail(
                f[0], f"{fn.__name__}: 계산 결과가 정의되지 않음(값이 모두 같거나 짝이 맞지 않음)"
            )
        return out

    wrap.__name__ = fn.__name__
    return wrap


OPS = {
    name: _guarded(fn)
    for name, fn in {
        "trend_test": trend_test,
        "slope_compare": slope_compare,
        "group_test": group_test,
        "normality": normality,
        "distribution_fit": distribution_fit,
        "correlation_test": correlation_test,
        "chi_square": chi_square,
        "structural_break": structural_break,
        "rate_test": rate_test,
        "forecast": forecast,
    }.items()
}
