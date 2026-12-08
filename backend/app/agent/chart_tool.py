"""차트 도구 (make_chart). exp/conversation-agent-1205 에서 옮김 (통합판 exp/integrated-1206).

무엇을 · 어떤 모양으로 그릴지는 조회 담당 LLM 이 정하고, 값은 엔진 결과(facts.shown)에서만 가져온다.
엔진 결과 → 화면 차트 모양은 askflow respond._chart, 모양 바꾸기 · 보기 목록은 기존 차트 코드
(charts.views, chart_views.reshape)를 그대로 쓴다.
여러 조회 결과는 연도별 꺾은선끼리, 단위가 같을 때만 한 그래프로 합친다. 못 그리면 이유를 돌려준다.
"""

from __future__ import annotations

import re
from typing import Any

from app.askflow import respond
from app.services.ask.chart_views import reshape
from app.services.presentation import charts

YEAR = re.compile(r"^\s*(\d{4})")
MAX_TOGETHER = charts.MAX_LINES


def _engine_chart(stored: dict[str, Any]) -> dict[str, Any] | None:
    """엔진 결과 하나 → 화면 차트. 계산한 결과(계획의 steps)를 표에서 꺼낸 값보다 먼저,
    각각은 계획이 보여 준 순서대로 꺾은선 · 막대 순으로 그린다.

    순위 · 상위 N 처럼 조회값과 계산 결과가 함께 오면 계산 결과(상위 5곳)를 그린다. 계산 결과가
    값 하나라 못 그리면(증감률 하나 등) 표에서 꺼낸 값으로 넘어간다 (12/06: 칸 많은 순으로 고르다
    상위 5곳 대신 전체 시도를 그린 문제. 계획의 show 순서는 규칙이 없어 순서로 가리지 않는다).
    """
    shown = _ranked_as_inputs(stored.get("shown") or [], stored.get("ranks") or {})
    raw = set(stored.get("raw") or [])
    for s in sorted(shown, key=lambda x: x["from"] in raw):
        for kind in ("line", "bar"):
            chart = respond._chart(shown, {"type": kind, "from": s["from"]})  # noqa: SLF001
            if chart:
                return _with_siblings(shown, raw, s, chart)
    return None


def rank_inputs(steps: list | None) -> dict[str, str]:
    """계획의 순위(rank) 단계 id → 그 입력 id. 순위 결과의 칸 값은 순위 숫자(단위 '위')다"""
    return {
        s["id"]: s["in"][0]
        for s in steps or []
        if isinstance(s, dict) and s.get("op") == "rank" and s.get("id") and s.get("in")
    }


def _ranked_as_inputs(shown: list[dict[str, Any]], ranks: dict[str, str]) -> list[dict[str, Any]]:
    """순위 결과는 그리지 않고, 그 입력 값을 순위 순서로 놓는다 (12/07 세진: '아파트 가구 비율이
    높은 지역'에서 그래프가 비율 대신 순위 숫자를 그려, 17위 제주가 맨 위 막대로 보임).
    값은 엔진이 낸 입력 그대로 — 순서만 순위를 따른다.
    입력이 보여 줄 결과에 없으면 순위 결과만 뺀다"""
    if not ranks:
        return shown
    by_from = {x["from"]: x for x in shown}
    out: dict[str, dict[str, Any]] = {}
    for x in shown:
        src = ranks.get(x["from"])
        if src is None:
            out.setdefault(x["from"], x)
            continue
        base = by_from.get(src)
        if base is None:
            continue
        order = {
            (c.get("region"), c.get("period"), c.get("label")): c.get("value")
            for c in x.get("cells") or []
        }

        def at(c: dict[str, Any], order: dict = order) -> tuple:
            return (c.get("period") or 0, order[(c.get("region"), c.get("period"), c.get("label"))])

        # 순위가 뺀 칸(전국 · 동부 · 읍부 등 계획의 exclude)은 그래프에서도 뺀다
        ranked = [
            c
            for c in base.get("cells") or []
            if order.get((c.get("region"), c.get("period"), c.get("label"))) is not None
        ]
        out[src] = {**base, "cells": sorted(ranked, key=at)}
    return list(out.values())


def _yearly_line(chart: dict[str, Any] | None) -> bool:
    return bool(chart and chart.get("type") == "line" and chart.get("category") == "연도")


def _with_siblings(
    shown: list[dict[str, Any]], raw: set, first: dict[str, Any], chart: dict[str, Any]
) -> dict[str, Any]:
    """연도별 꺾은선이면, 같은 조회 결과 안에서 따로 그려도 연도별 꺾은선이 되는 같은 종류
    (표에서 꺼낸 값끼리 · 계산 결과끼리) · 같은 단위의 값을 한 그래프의 선으로 함께 그린다
    (12/07 세진: 엔진이 마포구 · 용산구 출생아 수를 지역마다 따로 낸 결과에서 첫 값만 그려,
    '마포구·용산구' 제목에 마포구 선 하나만 나옴). 값 하나짜리 요약 · 다른 단위는 묶지 않는다"""
    if not _yearly_line(chart):
        return chart
    side = first["from"] in raw
    names = [first["from"]]
    regions = {c.get("region") for c in first.get("cells") or []}
    if not regions or None in regions or "" in regions:
        return chart
    for x in shown:
        if x is first or (x["from"] in raw) != side:
            continue
        if (x.get("unit") or "") != (first.get("unit") or "") or x.get("kind") != first.get("kind"):
            continue
        siblings = {c.get("region") for c in x.get("cells") or []}
        if not siblings or None in siblings or "" in siblings or regions & siblings:
            continue
        alone = respond._chart(shown, {"type": "line", "from": x["from"]})  # noqa: SLF001
        if _yearly_line(alone):
            names.append(x["from"])
            regions |= siblings
    if len(names) < 2:
        return chart
    labels = [next(x.get("label") or x["from"] for x in shown if x["from"] == n) for n in names]
    together = respond._chart(  # noqa: SLF001
        shown, {"type": "line", "from": names, "title": _common_title(labels)}
    )
    return together if _yearly_line(together) else chart


def _common_title(labels: list[str]) -> str:
    """선 이름(지역)이 따로 붙으니 제목은 라벨들의 공통 끝말('마포구 출생아 수' · '용산구 출생아 수'
    → '출생아 수'). 공통 끝말이 없으면 라벨을 잇는다"""
    words = [label.split() for label in labels]
    common: list[str] = []
    while (
        all(len(w) > len(common) for w in words) and len({w[-1 - len(common)] for w in words}) == 1
    ):
        common.insert(0, words[0][-1 - len(common)])
    return " ".join(common) if common else " · ".join(labels)


def _year(label: str) -> int | None:
    m = YEAR.match(label or "")
    return int(m.group(1)) if m else None


def _cut(chart: dict[str, Any], start: int | None, end: int | None) -> tuple[dict | None, str]:
    """연도 행만 남긴다. 연도 축이 아니면 그대로 둔다."""
    if chart.get("category") != "연도" or (start is None and end is None):
        return chart, ""
    rows = [
        r
        for r in chart["rows"]
        if (y := _year(r["label"])) is not None
        and (start is None or y >= start)
        and (end is None or y <= end)
    ]
    if len(rows) < 2:
        return None, "요청한 기간에 그릴 값이 두 해 이상 없습니다"
    return {**chart, "rows": rows}, ""


def _series_of(chart: dict[str, Any], name: str) -> list[tuple[str, dict[str, Any]]]:
    """꺾은선 차트를 (선 이름, {연도: 값}) 목록으로 푼다."""
    names = chart.get("series")
    if names:
        return [
            (
                f"{name} · {n}" if name else n,
                {r["label"]: (r.get("values") or [])[i] for r in chart["rows"]},
            )
            for i, n in enumerate(names)
        ]
    return [(name or chart.get("title") or "", {r["label"]: r.get("value") for r in chart["rows"]})]


def _together(parts: list[tuple[str, dict[str, Any]]], title: str) -> dict[str, Any]:
    lines = [s for name, chart in parts for s in _series_of(chart, name)]
    labels = sorted(
        {label for _, values in lines for label in values}, key=lambda x: (_year(x) or 0, x)
    )
    chart = {
        "type": "line",
        "title": title,
        "category": "연도",
        "unit": parts[0][1].get("unit") or "",
        "rows": [
            {"label": label, "value": None, "values": [values.get(label) for _, values in lines]}
            for label in labels
        ],
        "series": [name for name, _ in lines],
        "note": None,
        "count_unit": None,
    }
    chart["crowded"] = len(lines) > MAX_TOGETHER
    return chart


def _shaped(chart: dict[str, Any], view: str | None) -> tuple[dict[str, Any], str]:
    chart = {**chart, "views": charts.views(chart)}
    if not view:
        return {**chart, "view": charts.default_view(chart)}, ""
    shown, cannot = reshape(chart, view)
    return shown, cannot or ""


def make_chart(spec: dict[str, Any], results: dict[str, dict[str, Any]]) -> tuple[list[dict], dict]:
    """조회 결과 id 들로 차트를 만든다.

    Args:
        spec: LLM 이 고른 것. sources(결과 id), view, title, start/end(연도),
            layout(together | separate).
        results: 이 대화에서 저장한 조회 결과 {id: {chart, result, label, ...}}.

    Returns:
        (차트 목록, LLM 에 돌려줄 관찰). 값은 엔진 차트에서만 온다.
    """
    ids = [i for i in spec.get("sources") or [] if isinstance(i, str)]
    view = spec.get("view") or None
    if view not in (*charts.VIEWS, None):
        view = None
    start, end = spec.get("start"), spec.get("end")
    start = start if isinstance(start, int) else None
    end = end if isinstance(end, int) else None
    problems: list[str] = []
    notes: list[str] = []
    used_sources: set[str] = set()
    parts: list[tuple[str, dict[str, Any]]] = []
    combined: dict[str, list[tuple[str, dict]]] = {}
    for rid in ids:
        stored = results.get(rid)
        if stored is None:
            problems.append(f"{rid}: 이 대화에 없는 결과 id")
            continue
        if stored.get("combined") and spec.get("layout") != "separate":
            result = stored["shown"][0]
            period = result["cells"][0].get("period")
            year = _year(str(period))
            if (start is not None or end is not None) and (
                year is None
                or (start is not None and year < start)
                or (end is not None and year > end)
            ):
                problems.append(f"{rid}: 요청 기간에 그릴 계산 결과가 없음")
                continue
            combined.setdefault(result.get("unit") or "", []).append((rid, result))
            continue
        chart = _engine_chart(stored)
        if chart is None:
            problems.append(f"{rid}: 값이 하나뿐이거나 그릴 수치가 없어 그래프로 못 그림")
            continue
        chart, why = _cut(chart, start, end)
        if chart is None:
            problems.append(f"{rid}: {why}")
            continue
        parts.append((stored.get("label") or "", chart))
        used_sources.add(rid)
    for group in combined.values():
        in_range = [result for _, result in group]
        if len(in_range) > 1:
            chart = respond._chart(
                in_range,
                {
                    "type": "line" if view == "line" else "bar",
                    "from": [r["from"] for r in in_range],
                },
            )
            if chart:
                parts.append(("", chart))
                used_sources.update(rid for rid, _ in group)
                continue
        problems.append(
            f"{', '.join(rid for rid, _ in group)}: 같은 단위로 함께 그릴 계산 결과가 부족함"
        )
    if len(combined) > 1 and parts:
        notes.append("단위가 다른 계산 결과는 같은 축에 그리지 않았습니다")
    if not parts:
        return [], {
            "charts": [],
            "notes": [],
            "problems": problems or ["sources 가 비었습니다"],
            "used_sources": [],
        }

    title = (spec.get("title") or "").strip()
    built: list[dict[str, Any]] = []
    if len(parts) > 1 and spec.get("layout") != "separate":
        # 연도별 꺾은선은 단위가 같은 것끼리 한 그래프로 묶고, 나머지는 따로 그린다
        groups: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        alone: list[tuple[str, dict[str, Any]]] = []
        for name, chart in parts:
            if chart.get("type") == "line" and chart.get("category") == "연도":
                groups.setdefault(chart.get("unit") or "", []).append((name, chart))
            else:
                alone.append((name, chart))
        for group in groups.values():
            if len(group) > 1:
                own = title if len(groups) == 1 and not alone else ""
                built.append(_together(group, own or " · ".join(n for n, _ in group if n)))
            else:
                alone.insert(0, group[0])
        if len(groups) > 1:
            named = " · ".join(sorted(u or "단위 없음" for u in groups))
            notes.append(f"단위가 달라({named}) 단위별로 나눠 그렸습니다")
        if alone and groups and len(alone) > sum(len(g) == 1 for g in groups.values()):
            notes.append("연도별 추이가 아닌 결과는 따로 그렸습니다")
        parts = alone
    for name, chart in parts:
        own = title if len(parts) == 1 and not built else ""
        built.append({**chart, "title": own or chart.get("title") or name})
    shown = []
    for chart in built:
        chart, cannot = _shaped(chart, view)
        if cannot:
            notes.append(f"{chart.get('title')}: {cannot}")
        shown.append(chart)
    if notes:
        shown[0] = {**shown[0], "note": " / ".join(notes)}
    observation = {
        "charts": [
            {
                "title": c.get("title"),
                "view": c.get("view"),
                "series": c.get("series"),
                "unit": c.get("unit"),
                "points": len(c.get("rows") or []),
                "first": (c.get("rows") or [{}])[0].get("label"),
                "last": (c.get("rows") or [{}])[-1].get("label"),
            }
            for c in shown
        ],
        "notes": notes,
        "problems": problems,
        "used_sources": list(dict.fromkeys(rid for rid in ids if rid in used_sources)),
    }
    return shown, observation
