"""답을 어떻게 구했는지의 기록 (12/07 세진: '이렇게 구했어요' 칸).

LLM 판단이 틀릴 때마다 코드로 보정하지 않고, 엔진이 실제로 한 일 — 읽은 표와 칸 · 읽은 값 ·
수행한 연산 — 을 엔진 상태에서 그대로 꺼내 화면이 보여 준다. 새로 판단하거나 고치지 않는다
(칸 번호를 DB 의 칸 이름으로 바꾸고 시점 꼴을 글로 옮기는 것뿐).

값은 실제로 읽은 칸으로 부른다. LLM 이 쓴 설명(고른 이유, 가정, 칸 고르기의 '바꾼 조건')은 넣지
않는다 (12/07 세진: LLM 글을 보이면 실제 칸과 어긋나도 그 주장을 믿게 된다).
예외 둘 — 'goal'(계획 LLM 이 정한 목표: 값 · 계산 결과에 붙인 이름)과 'input'(엔진에 넘긴 문장).
무엇을 구하려 했는지가 보여야 실제 칸 · 연산과 어긋나는지 알 수 있어서 남긴다
(12/07 세진: '뭘 구하려고 ①~⑥을 더했는지 안 보임'). 화면은 'LLM이 정한 목표'로 따로 표시한다.

읽은 칸 · 연산은 공용 근거 기록(calculation_evidence.collect)에서 꺼낸다 (12/08: 근거 기록을
하나로 — 답 쓰기 · 보고서 · 로그와 화면이 같은 기록을 보고, 화면은 칸을 더 많이 · 이름을 붙일 뿐).
"""

from __future__ import annotations

from typing import Any

from app.askflow import tables
from app.askflow.calculation_evidence import collect
from app.askflow.exec import catalog
from app.askflow.nodes.answer import OP_KO

MAX_CELLS = 400  # 값마다 · 연산마다 기록할 칸 (화면은 처음 몇 칸 + 더보기)
MAX_CODES = 8  # 축마다 보여 줄 칸 이름 (시군구 전부 등은 앞 몇 개 + 개수)

# 답 쓰기 노드의 OP_KO 에 없는 연산 이름 (화면 기록용). 모르는 연산은 연산 이름 그대로
MORE_OP_KO = {
    "yoy_change": "전년 대비 증감률", "moving_average": "이동평균", "cumulative": "누적 합",
    "index": "지수(기준=100)", "count": "개수", "max": "최댓값", "min": "최솟값",
    "range": "범위(최대-최소)", "max_min_ratio": "최대/최소 배수", "mode": "최빈값",
    "quantile": "분위수", "std": "표준편차", "variance": "분산", "cv": "변동계수",
    "slope": "기울기", "slope_compare": "기울기 비교", "peaks": "정점", "streak": "연속 구간",
    "crossover": "교차 시점", "pick": "칸 고르기", "classify": "분류", "intersect": "교집합",
    "union": "합집합", "compare_pairs_direction": "짝별 증감 방향",
    "trend_test": "추세 검정", "structural_break": "구조 변화 검정", "group_test": "묶음 비교 검정",
    "normality": "정규성 검정", "correlation": "상관계수", "correlation_test": "상관 검정",
    "chi_square": "독립성 검정(카이제곱)", "rate_test": "율 비교 검정",
    "distribution_fit": "분포 맞추기", "forecast": "예측(지난 추세)",
}  # fmt: skip
OP_NAMES = {**MORE_OP_KO, **OP_KO}

PERIOD_KO = {
    "latest": "최신",
    "this_year": "올해",
    "last_year": "작년",
    "last_month": "지난달",
    "same_month_last_year": "전년 같은 달",
    "all": "전체 기간",
}


def period_text(p: Any) -> str:
    """계획의 시점 꼴 → 글. 모르는 꼴은 꼴 이름 그대로 (지어내지 않음)"""
    if isinstance(p, list):
        return " · ".join(period_text(x) for x in p)
    if not isinstance(p, dict):
        return "최신" if p is None else str(p)
    kind = p.get("kind")
    if kind in PERIOD_KO:
        return PERIOD_KO[kind]
    if kind == "year":
        return f"{p.get('year')}년"
    if kind == "years_ago":
        return f"{p.get('n')}년 전"
    if kind == "last_n_years":
        return f"최근 {p.get('n')}년"
    if kind == "last_n_months":
        return f"최근 {p.get('n')}개월"
    if kind == "range":
        return f"{p.get('from')}~{p.get('to')}년"
    if kind == "since":
        return f"{p.get('year')}년부터"
    if kind == "years_from":
        return f"{p.get('year')}년부터 {p.get('n')}년"
    if kind in ("month", "month_of"):
        return f"{p.get('year') or ''}{'년 ' if p.get('year') else ''}{p.get('month')}월"
    if kind == "month_range":
        return f"{p.get('from_month')}~{p.get('to_month')}월"
    if kind == "quarter":
        return f"{p.get('quarter')}분기"
    return str(kind or p)


def _when(period: Any) -> str:
    if not isinstance(period, int):
        return str(period or "")
    return f"{period // 100}년 {period % 100}월" if period > 9999 else f"{period}년"


def _cell_line(c: dict[str, Any]) -> str:
    where = " · ".join(
        str(x) for x in (c.get("region"), _when(c.get("period")), c.get("label")) if x
    )
    return f"{where} = {c.get('text')}" if where else str(c.get("text"))


def _names(codes: list[int], by_key: dict[int, Any]) -> list[str]:
    out = [(by_key[k].path or by_key[k].name) if k in by_key else str(k) for k in codes]
    if len(out) > MAX_CODES:
        return [*out[:MAX_CODES], f"외 {len(out) - MAX_CODES}개"]
    return out


def _picked(read: dict[str, Any]) -> dict[str, Any]:
    """칸 고르기가 고른 항목 · 축별 칸 → 이름 (번호는 표의 실제 칸 코드).
    read: 공용 근거 기록의 값 하나 (table · item · items · filters · each)"""
    try:
        axes = {a.dim: a for a in catalog.axes(read["table"])}
    except Exception:  # 표 정보를 못 읽어도 나머지 기록은 보여 준다
        axes = {}
    item_axis = axes.get(0)
    item_codes = {c.key: c for c in item_axis.codes} if item_axis else {}
    item = item_codes.get(read.get("item"))
    each = read.get("each")
    picks = []
    for dim, codes in sorted((int(k), v) for k, v in (read.get("filters") or {}).items()):
        axis = axes.get(dim)
        by_key = {c.key: c for c in axis.codes} if axis else {}
        picks.append(
            {
                "axis": axis.name if axis else f"축 {dim}",
                "cells": _names(list(codes), by_key),
                **({"each": True} if each is not None and dim in each else {}),
            }
        )
    items = read.get("items") or []
    if len(items) > 1:  # 항목 여럿 (항목마다 따로 읽음) — 이름을 모두 (많으면 앞 몇 개 + 개수)
        return {"item": ", ".join(_names(list(items), item_codes)), "axes": picks}
    return {"item": item.name if item else str(read.get("item")), "axes": picks}


def build(state: dict[str, Any]) -> dict[str, Any] | None:
    """엔진 상태 하나 → 기록. 계획이 없으면(표 안내 · 되묻기 등) None.
    연산 입력은 {kind: value|step, n: 몇 번째} — 화면이 ① · 계산 1 처럼 부른다"""
    plan = state.get("plan") or {}
    if not plan.get("values"):
        return None
    facts = state.get("facts") or {}
    cells = state.get("cells") or {}
    found = cells.get("found") or {}
    missing = set(cells.get("missing") or [])
    calc = collect(state, max_cells=MAX_CELLS)  # 공용 근거 기록 (화면은 칸을 더 많이)
    read = calc.get("inputs") or {}
    values = []
    for v in plan.get("values") or []:
        if not isinstance(v, dict) or not v.get("id"):
            continue
        vid = v["id"]
        f = found.get(vid) or {}
        r = read.get(vid) or {}
        tbl = r.get("table") or f.get("table")
        meta = tables.meta(tbl) if tbl else None
        got = r.get("cells") or []
        all_cells = ((facts.get("values") or {}).get(vid) or {}).get("cells") or []
        values.append(
            {
                "id": vid,
                # LLM 이 정한 목표 (계획의 measure) — 실제 칸 이름과 따로 보인다
                **({"goal": v["measure"]} if v.get("measure") else {}),
                # 계획이 정한 시점 꼴을 코드가 글로 (실제로 읽은 시점과 나란히 보인다)
                "asked_period": period_text(v.get("period")),
                # 출처 칸(화면)이 표마다 기관 · 조사 · KOSIS 주소를 보인다
                "table": {
                    "id": tbl,
                    **{k: (meta or {}).get(k) for k in ("name", "org", "survey", "url")},
                }
                if tbl
                else None,
                **(_picked(r) if r.get("table") and r.get("item") is not None else {}),
                # 읽은 시점은 칸 한도와 상관없이 읽은 칸 전부에서
                "read_periods": sorted(
                    {_when(c.get("period")) for c in all_cells if c.get("period")}
                ),
                "cells": [_cell_line(c) for c in got],
                "more": r.get("omitted") or 0,
                **({"not_found": True} if vid in missing or (not f and not got) else {}),
            }
        )
    ref = {x["id"]: {"kind": "value", "n": i} for i, x in enumerate(values, 1)}
    goals = {  # 계산 결과에 계획 LLM 이 붙인 이름 (보여 줄 결과만 있음)
        x["from"]: x["label"]
        for x in (plan.get("output") or {}).get("show") or []
        if isinstance(x, dict) and x.get("from") and x.get("label")
    }
    steps = []
    for n, s in enumerate(calc.get("steps") or [], 1):
        args = {k: v for k, v in (s.get("args") or {}).items() if v not in (None, [], {})}
        result = list(s.get("result") or [])
        if s.get("op") == "rank":  # 순위는 1위부터 (표 순서대로 두면 '17위'가 먼저 보임)
            result.sort(key=lambda c: (c.get("value") is None, c.get("value") or 0))
        steps.append(
            {
                "id": s.get("id"),
                "n": n,
                "op": s.get("op"),
                "op_ko": OP_NAMES.get(s.get("op"), s.get("op")),
                **({"goal": goals[s["id"]]} if goals.get(s.get("id")) else {}),
                "in": [ref.get(i, {"kind": "other", "id": i}) for i in s.get("in") or []],
                **({"args": args} if args else {}),
                "result": [_cell_line(c) for c in result],
                "more": max(0, (s.get("cells_total") or s.get("cells") or 0) - len(result)),
                # 입력에는 있는데 이 연산 결과에서 빠진 칸 (순위 · 거르기가 뺀 전국 · 동부 등)
                **({"dropped": s["dropped"]} if s.get("dropped") else {}),
                **({"missing": s["missing"]} if s.get("missing") else {}),
            }
        )
        ref[s.get("id")] = {"kind": "step", "n": n}
    # 값마다 '읽었지만 계산에서 뺀 칸' — 그 값을 바로 입력으로 받은 연산이 뺀 칸
    for v in values:
        dropped = sorted(
            {
                d
                for st in steps
                if {"kind": "value", "n": ref[v["id"]]["n"]} in st["in"]
                for d in st.get("dropped") or []
            }
        )
        if dropped:
            v["dropped"] = dropped
    # 칸 고르기 LLM 이 쓴 '바꾼 조건' 글은 빼고, 코드가 읽으며 바꾼 것(옛 지역 코드 · 직전 시점)만
    llm_said = {f"{vid}: {f['changed']}" for vid, f in found.items() if f.get("changed")}
    return {
        "input": (state.get("route") or {}).get("question_full") or state.get("question"),
        "values": values,
        "steps": steps,
        "changed": [c for c in facts.get("changed") or [] if c not in llm_said],
        "missing": facts.get("missing") or [],
    }
