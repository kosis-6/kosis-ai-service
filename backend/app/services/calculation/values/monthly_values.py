"""월별 자료의 기간 조건과 계산 방식을 처리한다."""

import re

from app.services.calculation import (
    computing,
    indicator_values,
)
from app.services.language.josa import josa
from app.services.qa import correction
from app.services.qa.patterns import (
    HALF,
    MONTH_ONE,
    MONTH_SPAN,
    QUARTER,
)
from app.services.statistics import indicators, lookup


def months_asked(question):
    out = []
    for m in MONTH_SPAN.finditer(question):
        a, b = int(m[1]), int(m[2])
        if 1 <= a <= b <= 12:
            out.append((a, b))
    rest = MONTH_SPAN.sub(" ", question)
    for word, span in HALF.items():
        if word in rest:
            out.append(span)
    for m in QUARTER.finditer(rest):
        q = int(m[1])
        out.append((q * 3 - 2, q * 3))
    for m in MONTH_ONE.finditer(rest):
        if 1 <= (a := int(m[1])) <= 12:
            out.append((a, a))
    return [list(x) for x in dict.fromkeys(out)]


MONTH_POINT = re.compile(r"\d{1,2}\s*월\s*(?:말|기준|현재|\d+\s*일)")


MONTH_END = re.compile(r"(?<![\d개])(\d{1,2})\s*월\s*(?:말|기준|현재)")


def _month_ends(question, parsed):
    """인구 계산 지표는 한 시점의 값이라 '3월 말 · 3월 기준 · 3월 현재'도 그달 말 값을 묻는다"""
    sp = indicators.spec(parsed.get("indicator") or "")
    if not (sp and sp.get("method") == "computed"):
        return []
    found = (int(m[1]) for m in MONTH_END.finditer(question))
    return [[m, m] for m in dict.fromkeys(found) if 1 <= m <= 12]


def _month_points_ok(question, parsed):
    """질문의 달을 계산에 붙이는가. 인구 계산 지표는 한 시점의 값이라 '3월' · '3월 말' 모두 그달
    말 값이다 (KOSIS 월별 인구). 다른 지표의 '3월 말 · 3월 기준'은 그달의 값이 아니라 시점 말이다"""
    sp = indicators.spec(parsed.get("indicator") or "")
    if sp and sp.get("method") == "computed":
        return True
    return not MONTH_POINT.search(question)


def _month_label(m0, m1):
    return f"{m0}월" if m0 == m1 else f"{m0}~{m1}월"


def _annual_only(name):
    """인구 계산 지표: 한 달을 물으면 KOSIS 월별 자료의 그달 말 값이고(기준 시점 as_of),
    그 값을 받지 못했거나 여러 달을 물으면 연간(12월 말) 값이다 (lookup 지표는 월별 자료를
    쓰거나 값 없음으로 끝난다)"""
    if name in ("인구 구성", indicators.AGE_BANDS):
        return True
    sp = indicators.spec(name or "")
    return bool(sp) and sp.get("method") != "lookup"


def _annual_note(r, name, months=None):
    """달을 물었는데 연간 값으로 답했다고 밝힌다. 인구는 한 시점의 값이라 여러 달을 더하지 않는다"""
    if months and months[0] != months[1]:
        why = f"한 시점의 값이라 여러 달({_month_label(*months[:2])})을 더할 수 없어"
    else:
        why = "그달 월별 자료가 없어"
    note = f"{josa(name, '은는')} {why} {r['year']}년 연간 값으로 답했습니다"
    if note not in (r.get("notes") or []):
        r.setdefault("notes", []).append(note)


def _with_months(q):
    months = q.get("months_each") or []
    if each := correction._each_month_end(q, months):
        q, months = {**q, "months_each": each}, each
    if len(months) > 1:
        parts = [computing.compute({**q, "months_each": [m]}) for m in months]
        return indicator_values._combine(parts, by="month")
    m0, m1 = months[0]
    token = lookup.MONTHS.set((m0, m1))
    try:
        result = computing.compute(
            {
                **q,
                "months_each": None,
                "months": None,
                "asked": {**(q.get("asked") or {}), "latest": False},
            }
        )
    finally:
        lookup.MONTHS.reset(token)
    for r in indicator_values._leaves(result):
        if r.get("year") and _annual_only(r.get("indicator")):
            # 인구 계산 지표의 실제 시점은 기준 시점(as_of: 그달 말)이다. 없으면 연간 값이다
            if not r.get("as_of"):
                _annual_note(r, r.get("indicator") or "", (m0, m1))
        elif r.get("year"):
            r["as_of"] = f"{r['year']}년 {_month_label(m0, m1)}"
            r["month_label"] = _month_label(m0, m1)
            r["months"] = [m0, m1]
            summed = "을 더한 값" if m1 > m0 else ""
            r.setdefault("notes", []).append(
                f"KOSIS 월별 자료의 {_month_label(m0, m1)} 값{summed}입니다"
            )
    return result
