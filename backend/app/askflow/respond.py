"""그래프 상태 → 새 /ask 응답 (12/04 결정 · 설계초안 5절).

새 키: status · answer · summary · facts · basis · chart · clarification · refusal · sources ·
session_id · trace. 화면을 깨지 않게 지금 화면이 읽는 모양(summary.headline, chart 의 Chart 모양,
sources)을 그대로 따르고, 보고서 에이전트용 figures 도 당분간 같이 낸다 (보고서 설계 때 facts 로).
DB를 읽으므로(표 이름 · 주소) 동기 함수 — 라우트에서 스레드로 부른다.
"""

import re
from typing import Any

from app.askflow import tables
from app.askflow.exec import units
from app.services.presentation import charts

STATUS = {  # 답 쓰기 노드 상태 → 응답 status
    "answered": "answered",
    "clarify": "clarify",
    "table_guide": "tables",
    "refused": "refused",
    "failed": "failed",
}
PICK_OPS = ("top_n", "bottom_n", "top_pct", "argmax", "argmin", "rank")
CROWDED = 6
MANY_REGIONS = 3  # 이보다 많으면 figure 의 지역 조건을 지역 단위(시도 · 시군구)로
# 숫자 표시 글: '-3.2%' · '2.26배' · '41,605명' · '100.0' (숫자 뒤에는 숫자 없는 단위만)
_NUMBER_TEXT = re.compile(r"[+-]?[\d,]+(?:\.(\d+))?[^\d]*")
# 단위가 값 앞에 오는 글: '100명당 0.49' · '천명당 4.9' (units.show 12/06)
_UNIT_FIRST_TEXT = re.compile(r"\S*당\s+[+-]?[\d,]+(?:\.(\d+))?|\d\S*\s+[+-]?[\d,]+(?:\.(\d+))?")
TEXT_KINDS = ("label", "labels", "bool")  # 글로 답하는 결과 (최빈 · 등급 · 예/아니오 · 방향 · 시점)


def build(state: dict, session_id: str | None) -> dict[str, Any]:
    ans = state.get("answer") or {}
    facts = state.get("facts") or {}
    status = STATUS.get(ans.get("status"), "failed")
    shown = facts.get("shown") or []
    resp: dict[str, Any] = {
        "status": status,
        "answer": ans.get("text") or "",
        "question": (state.get("route") or {}).get("question_full") or state.get("question"),
        "summary": _summary(ans) if status == "answered" else None,
        "facts": _facts(shown),
        "basis": _basis(state),
        "chart": _chart(shown, ans.get("chart")) if status == "answered" else None,
        "clarification": _clarification(ans) if status == "clarify" else None,
        "refusal": _refusal(state, ans) if status in ("refused", "failed") else None,
        "sources": _sources(state),
        "notice": " ".join(state.get("notices") or []) or None,
        "session_id": session_id,
        "figures": _figures(shown, state) if status == "answered" else None,
        "tables": ans.get("tables"),
        # 검정 · 예측 결과 (ASKFLOW_STATS, 12/06 실험): [{title, h0, p, how, caveats, svg …}]
        "analysis": ans.get("analysis") if status == "answered" else None,
        "trace": [
            {k: v for k, v in t.items() if k in ("node", "model", "missing", "status", "errors")}
            for t in state.get("trace") or []
        ],
    }
    return resp


def _summary(ans: dict) -> dict:
    return {
        "headline": ans.get("summary") or (ans.get("text") or "").split(". ")[0],
        "points": list(ans.get("basis") or [])[:4],
        "cautions": list(ans.get("notes") or [])[:2],
    }


def _when(p: int | None) -> str | None:
    if not p:
        return None
    return f"{p // 100}년 {p % 100}월" if p > 9999 else f"{p}년"


def _facts(shown: list[dict]) -> list[dict]:
    return [
        {
            "label": s.get("label") or s["from"],
            "from": s["from"],
            "value": c.get("value"),
            "text": c.get("text"),
            "unit": s.get("unit"),
            "kind": s.get("kind"),
            "period": _when(c.get("period")),
            "region": c.get("region") or None,
            "item": c.get("label"),
        }
        for s in shown
        for c in s.get("cells") or []
    ]


def _basis(state: dict) -> dict:
    facts = state.get("facts") or {}
    plan = state.get("plan") or {}
    steps = [
        f"{s['id']} = {s['op']}({', '.join(s.get('in') or [])})" for s in facts.get("steps") or []
    ]
    return {
        "restated": plan.get("restated"),
        "values": {vid: v.get("source") for vid, v in (facts.get("values") or {}).items()},
        "formula": "; ".join(steps),
        "metrics": plan.get("metrics") or [],
        "assumptions": plan.get("assumptions") or [],
        "differences": list(facts.get("changed") or []) + list(facts.get("missing") or []),
    }


def _varying(cells: list[dict]) -> tuple[bool, bool, bool]:
    """칸들 사이에 실제로 달라지는 것 (지역 · 시점 · 항목) — 행 이름에 그것만 적는다"""
    return (
        len({c.get("region") for c in cells}) > 1,
        len({c.get("period") for c in cells}) > 1,
        len({c.get("label") for c in cells}) > 1,
    )


def _row_label(c: dict, vary: tuple[bool, bool, bool]) -> str:
    """행 이름: 달라지는 것만 잇는다. 추이에 지역 이름만 적으면 해마다 같은 이름이 된다"""
    region, period, label = vary
    parts = [
        c.get("region") if region else None,
        c.get("label") if label else None,
        _when(c.get("period")) if period else None,
    ]
    name = " ".join(p for p in parts if p)
    return name or c.get("region") or c.get("label") or _when(c.get("period")) or ""


def _place(c: dict) -> str:
    return c.get("region") or c.get("label") or ""


def _picked(shown: list[dict], want: Any) -> list[dict]:
    """답 쓰기가 그리라고 한 결과(from: 이름 하나 또는 목록). 지역마다 따로 계산한 값처럼
    여러 결과를 한 차트로 그릴 때는 목록으로 온다. 단위가 다르면 한 축에 그릴 수 없어 그리지
    않는다 (일부만 골라 그리지 않는다). 이름이 없으면 첫 결과"""
    names = want if isinstance(want, list) else [want] if want else []
    if not names:
        return shown[:1]
    picked = [x for n in names for x in shown if x["from"] == n]
    if len({x.get("unit") for x in picked}) > 1:
        return []
    return picked


def _chart(shown: list[dict], want: dict | None) -> dict | None:
    """답 쓰기가 고른 결과를 지금 화면의 Chart 모양(line · bar)으로 (모양만, 값은 그대로).

    화면 약속: 꺾은선(line)의 행 이름은 연도 숫자('2022')이고 화면이 '년'을 붙인다 (말풍선 ·
    증감 보기 · 지역별 작은 꺾은선 모두). 월별 값은 연도 숫자로 쓸 수 없어 막대로 그린다.
    보기 버튼은 기존 경로와 같은 규칙(charts.views)을 따른다 — 보기 저장(set_chart_view)이 그
    규칙으로 맞는지 보기 때문.
    """
    if not want or want.get("type") not in ("bar", "line"):
        return None
    picked = _picked(shown, want.get("from"))
    if not picked:
        return None
    s = picked[0]
    # 선 · 막대 이름: 지역(없으면 칸 이름). 여러 결과가 같은 지역 · 시점을 가지면(원래 값과
    # 이동평균처럼) 지역으로는 갈리지 않으니 결과 라벨로 가른다
    by_name = len(picked) > 1 and len(
        {_place(c) for x in picked for c in x.get("cells") or []}
    ) < len(picked)
    cells = [
        {
            **c,
            # 차트 값도 화면 글의 자릿수로 (예측 값 195820.511 → 195,821)
            "value": _shown_value(c, x.get("kind") or "", x.get("unit") or ""),
            "_name": (x.get("label") or x["from"]) if by_name else _place(c),
        }
        for x in picked
        for c in x.get("cells") or []
        if c.get("value") is not None
    ]
    if len(cells) < 2:
        return None
    periods = sorted({c.get("period") for c in cells if c.get("period")})
    places = list(dict.fromkeys(c["_name"] for c in cells))
    # 제목은 답 쓰기가 준 것(chart.title)을 쓰고, 없으면 그린 결과의 라벨
    base = {"title": want.get("title") or s.get("label") or s["from"], "unit": s.get("unit") or ""}
    yearly = all(p <= 9999 for p in periods)
    if want["type"] == "line" and len(periods) > 1 and yearly:
        series = [p for p in places if p] if len(places) > 1 else None
        rows = []
        for p in periods:
            at = {c["_name"]: c["value"] for c in cells if c.get("period") == p}
            if series:
                rows.append({"label": str(p), "value": None, "values": [at.get(x) for x in series]})
            else:
                rows.append({"label": str(p), "value": next(iter(at.values()), None)})
        chart = {
            **base,
            "type": "line",
            "category": "연도",
            "rows": rows,
            "series": series,
            # 꺾은선이 6개를 넘으면 화면이 지역별 작은 꺾은선으로 그린다 (화면의 Chart.crowded)
            "crowded": bool(series and len(series) > CROWDED),
        }
        return _with_refs({**chart, "views": charts.views(chart)}, shown, want)
    vary = _varying(cells)
    only_years = vary[1] and not vary[0] and not vary[2] and yearly
    values = [c["value"] for c in cells]
    if not only_years and values not in (sorted(values), sorted(values, reverse=True)):
        # 가로 막대는 큰 순 (화면 Chart.type 설명 · 기존 경로와 같게). 순위 결과처럼 이미 값
        # 순서인 막대(작은 순 포함)는 그 순서 그대로
        cells = sorted(cells, key=lambda c: -c["value"])
    rows = [
        {"label": str(c["period"]) if only_years else _row_label(c, vary), "value": c["value"]}
        for c in cells
    ]
    category = "지역" if vary[0] else "연도" if only_years else "시점" if vary[1] else "항목"
    chart = {**base, "type": "bar", "category": category, "rows": rows}
    if vary[0] and not vary[1] and not vary[2]:
        # 지도: 막대가 모두 시도(또는 '시도 시군구') 이름일 때만 (기존 경로와 같은 판정)
        found = charts._map([{"region": c.get("region"), "value": c["value"]} for c in cells])
        if found:
            chart["map"] = found
    return _with_refs({**chart, "views": charts.views(chart)}, shown, want)


def _with_refs(chart: dict, shown: list[dict], want: dict) -> dict:
    """답 쓰기가 고른 기준선(chart.refs: 결과 이름 목록 — 평균 · 중앙값 · 전국 값 등)을 차트에.

    계약 검사만 한다: 있는 결과 이름 · 값 하나 · 차트와 같은 단위. 맞지 않는 이름은 긋지 않는다
    (다른 값으로 바꿔 긋지 않는다 — 다시 쓰게 하는 검사는 답 쓰기 노드 몫).
    """
    refs = []
    names = want.get("refs") or []
    for name in [names] if isinstance(names, str) else names:
        s = next((x for x in shown if x["from"] == name), None)
        cells = [c for c in (s or {}).get("cells") or [] if c.get("value") is not None]
        if not s or len(cells) != 1 or (s.get("unit") or "") != chart["unit"]:
            continue
        if s.get("kind") in TEXT_KINDS:
            continue
        value = _shown_value(cells[0], s.get("kind") or "", s.get("unit") or "")
        refs.append({"label": s.get("label") or name, "value": value})
    return {**chart, "refs": refs} if refs else chart


def _clarification(ans: dict) -> dict:
    c = ans.get("clarify") or {}
    return {
        "kind": c.get("kind") or "route",
        "prompt": ans.get("text") or c.get("ask") or "",
        "options": list(c.get("options") or []),
        "proposal": c.get("proposal"),
    }


def _refusal(state: dict, ans: dict) -> dict:
    route = (state.get("route") or {}).get("route")
    code = {
        "refuse_causal": "causal",
        "refuse_not_stats": "not_statistics",
        "refuse_out_of_scope": "out_of_scope",
    }.get(route)
    if code is None:
        code = "out_of_scope" if not (state.get("pick") or {}).get("tbl_id") else "no_value"
    missing = (state.get("facts") or {}).get("missing") or []
    return {
        "reason_code": code,
        "reason": (state.get("route") or {}).get("reason"),
        "missing": missing[:5],
        "alternatives": [],
    }


def _sources(state: dict) -> list[dict]:
    found = ((state.get("cells") or {}).get("found") or {}).values()
    ids = list(dict.fromkeys([c["table"] for c in found if c.get("table")]))
    if not ids and (state.get("pick") or {}).get("tbl_id"):
        ids = [state["pick"]["tbl_id"]]
    out = []
    for t in ids:
        m = tables.meta(t)
        if m:
            out.append(
                {
                    "name": f"{m['org']} 「{m['name']}」 ({t})",
                    "basis": m["survey"] or "",
                    "tbl_id": t,
                    "url": m["url"],
                }
            )
    return out


def _shown_value(c: dict, kind: str = "", unit: str = "") -> float:
    """사용자가 본 자릿수의 값. 계산 값은 끝자리가 길게 남는다(-3.246795…).

    화면 글(text)이 '숫자 + 단위' 꼴이면 그 자릿수로 맞춘다. 설명 글('짝 17개로 계산 …',
    '2015 438,420명 → …')이면 글 속 숫자를 자릿수로 읽지 않고 계산 엔진의 종류별 자릿수
    규칙(units.show)을 따른다.
    """
    value = c["value"]
    text = (c.get("text") or "").strip()
    m = _NUMBER_TEXT.fullmatch(text) or _UNIT_FIRST_TEXT.fullmatch(text)
    if not m:
        shown = units.show(value, kind, unit)
        m = _NUMBER_TEXT.fullmatch(shown) or _UNIT_FIRST_TEXT.fullmatch(shown)
    if not m:
        return value
    places = len(next((g for g in m.groups() if g), ""))
    return round(value, places) if places else round(value)


def _projected(state: dict, name: str) -> bool:
    """이 결과가 장래추계 값에서 나왔나: 계획의 값(values[].projection)을 단계 입력을 따라 본다"""
    plan = state.get("plan") or {}
    values = {v.get("id"): v for v in plan.get("values") or [] if isinstance(v, dict)}
    steps = {s.get("id"): s for s in plan.get("steps") or [] if isinstance(s, dict)}
    seen: set[str] = set()

    def walk(n: str) -> bool:
        if n in seen:
            return False
        seen.add(n)
        if n in values:
            return bool(values[n].get("projection"))
        return any(walk(x) for x in (steps.get(n) or {}).get("in") or [] if isinstance(x, str))

    return walk(name)


def _input_times(state: dict, name: str) -> list[int]:
    """이 결과를 계산하는 데 쓴 원래 값들의 시점 (계획 단계 입력을 따라 facts.values 에서)"""
    plan = state.get("plan") or {}
    steps = {s.get("id"): s for s in plan.get("steps") or [] if isinstance(s, dict)}
    values = (state.get("facts") or {}).get("values") or {}
    seen: set[str] = set()
    out: set[int] = set()

    def walk(n: str) -> None:
        if n in seen:
            return
        seen.add(n)
        if n in values:
            out.update(c["period"] for c in values[n].get("cells") or [] if c.get("period"))
            return
        for x in (steps.get(n) or {}).get("in") or []:
            if isinstance(x, str):
                walk(x)

    walk(name)
    return sorted(out)


def _period_text(times: list[int]) -> str | None:
    """기존 figure 와 같은 꼴: '2024년' · '2021~2025년' · '2025년 9월~2026년 10월'"""
    if not times:
        return None
    # 연도(2024)와 월(202611)을 시간 순서로 (숫자 그대로 줄 세우면 2052 가 202611 앞에 온다)
    times = sorted(set(times), key=lambda p: p * 100 if p <= 9999 else p)
    if len(times) == 1:
        return _when(times[0])
    if all(p <= 9999 for p in times):
        return f"{times[0]}~{times[-1]}년"
    if all(p > 9999 for p in times):
        return f"{_when(times[0])}~{_when(times[-1])}"
    years = [p for p in times if p <= 9999]
    months = [p for p in times if p > 9999]
    if max(years) < min(months) // 100:
        # 연간 값 뒤에 올해 최신 달이 이어짐 (예: 2021~2025년 + 2026년 11월) → 하나의 기간
        return f"{_when(times[0])}~{_when(times[-1])}"
    # 그 밖에 연도 값과 월 값이 섞임 = 시점이 다른 값들 (예: 최신 월 + 2052년 추계). 잇지 않는다
    return " · ".join(_when(p) or "" for p in times[:3]) + (" 외" if len(times) > 3 else "")


def _figures(shown: list[dict], state: dict) -> list[dict]:
    """보고서 에이전트가 읽는 figures (기존 figure 모양 · services/figure.figure_of 와 같은 약속).

    추이의 대표 값은 마지막 시점 값, 기간은 '2021~2025년'. 보고서 설계 때 facts 로 옮긴다 (12/04).
    """
    steps = {
        s.get("id"): s for s in (state.get("plan") or {}).get("steps") or [] if isinstance(s, dict)
    }
    tbl_ids = [s["tbl_id"] for s in _sources(state)]
    out = []
    for s in shown:
        cells = [c for c in s.get("cells") or [] if c.get("value") is not None]
        if not cells or s.get("kind") in TEXT_KINDS:
            # 글로 답한 결과(최빈 지역 · 등급 · 예/아니오 · 방향)는 숫자 칸에 넣으면 다른 뜻이
            # 된다(최빈 '전라남도'가 26.2로). 보고서 수치에서 뺀다 — 답 문장 · 요약에는 남는다
            continue
        op = (steps.get(s["from"]) or {}).get("op")
        periods = {c.get("period") for c in cells}
        kind = (
            "ranking"
            if op in PICK_OPS
            else "series"
            if len(periods) > 1
            else "compare"
            if len(cells) > 1
            else "value"
        )
        vary = _varying(cells)
        regions = list(dict.fromkeys(c.get("region") for c in cells if c.get("region")))
        # 지역이 많으면 이름을 잇지 않고 지역 단위로 (기존 figure 의 level · 지도 판정과 같은 규칙)
        level = charts.map_level(regions) if len(regions) > MANY_REGIONS else None
        times = sorted(p for p in periods if p)
        if kind == "value" and s["from"] in steps:
            # 추이에서 낸 값 하나(연평균 증감률 · 기울기 · 증감)는 결과 칸에 끝 시점만 남는다.
            # 기간은 계산에 쓴 원래 값의 시점으로 ('2024년'이 아니라 '2015~2024년')
            span = _input_times(state, s["from"])
            if len(span) > 1:
                times = span
        rows = [
            {
                "label": _row_label(c, vary),
                "value": _shown_value(c, s.get("kind") or "", s.get("unit") or ""),
                # 순위 답의 표(보고서)는 순위 칸을 읽는다. 칸 순서가 계산이 낸 순위다
                "rank": i + 1 if kind == "ranking" else None,
            }
            for i, c in enumerate(cells)
        ]
        value = (
            rows[0]["value"] if len(rows) == 1 else rows[-1]["value"] if kind == "series" else None
        )
        out.append(
            {
                "label": s.get("label") or s["from"],
                "indicator": s.get("label") or s["from"],
                "value": value,
                "unit": s.get("unit") or "",
                "kind": kind,
                "conditions": {
                    "region": level or (" · ".join(regions) if regions else None),
                    "period": _period_text(times),
                },
                "is_projection": _projected(state, s["from"]),
                "formula": None,
                "operands": [],
                # 값 하나는 기존 figure 처럼 rows 없이 (보고서 표가 '항목 · 값' 한 줄로 그린다)
                "rows": [] if kind == "value" else rows,
                "change": None,
                "tbl_ids": tbl_ids,
            }
        )
    return out
