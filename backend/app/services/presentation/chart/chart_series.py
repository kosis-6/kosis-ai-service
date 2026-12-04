"""시점과 지역별 통계값을 차트 계열로 구성한다."""

from __future__ import annotations

from app.services.presentation import charts
from app.services.presentation.chart import chart_breakdowns

MAX_BARS = 15


def _line(result: dict) -> dict | None:
    rows = [
        {"label": f"{s['year']}", "value": s["value"] if charts._number(s.get("value")) else None}
        for s in result["series"]
    ]
    if sum(r["value"] is not None for r in rows) < 2:
        return None
    years = f"{rows[0]['label']}~{rows[-1]['label']}년"
    return {
        "type": "line",
        "title": charts._title(
            result.get("region"), result.get("indicator"), charts._sex(result), years
        ),
        "category": "연도",
        "rows": rows,
    }


def _lines(result: dict) -> dict | None:
    parts = result["split"]
    if charts.omission_reason(result):
        return None
    names = [p.get("region") or "" for p in parts]
    by_year = [
        {s["year"]: s["value"] if charts._number(s.get("value")) else None for s in p["series"]}
        for p in parts
    ]
    years = sorted({y for values in by_year for y in values})
    rows = [
        {"label": f"{y}", "value": None, "values": [values.get(y) for values in by_year]}
        for y in years
    ]
    if len(rows) < 2:
        return None
    first = parts[0]
    span = f"{rows[0]['label']}~{rows[-1]['label']}년"
    return {
        "type": "line",
        "title": charts._title(first.get("indicator"), charts._sex(first), span),
        "category": "연도",
        "rows": rows,
        "series": names,
        "unit": first.get("unit") or "",
        "crowded": len(names) > charts.MAX_LINES,
    }


def _keep_ends(rows: list[dict], limit: int = MAX_BARS) -> list[dict]:
    """limit개로 줄이되 가장 높은 곳 · 가장 낮은 곳은 남긴다 (답 문장이 둘을 말한다).
    남녀 묶음 막대는 남녀마다 따로 말하므로 남녀마다 남긴다"""
    # 비교 본문과 같은 순서로 동률을 처리한다. 최댓값은 앞, 최솟값은 뒤의 지역을 보존한다.
    ordered = range(len(rows))
    ends = set()
    for sizes in zip(*(r.get("values") or [r["value"]] for r in rows), strict=True):
        ends |= {max(ordered, key=sizes.__getitem__), min(reversed(ordered), key=sizes.__getitem__)}
    rest = [i for i in range(len(rows)) if i not in ends][: limit - len(ends)]
    return [rows[i] for i in sorted(ends | set(rest))]


def _named_below(result: dict, items: list[dict]) -> tuple[int, str] | None:
    """순위 답 문장이 말하는 지역 가운데 위에서 MAX_BARS개 밖에 있는 것 → (막대 위치, 안내 말).
    qa 순위 요약과 같은 조건: 특정 지역의 순위를 물었으면 그 지역('세종은 17위'),
    전체 지역의 순위면 마지막 지역('가장 낮은 곳은 세종'). 값이 있어야 막대로 남길 수 있다"""
    drawn = [x for x in items if charts._number(x.get("value"))]  # 막대로 그리는 순서 그대로
    if target := result.get("target"):
        name = target.get("region")
    elif len(items) == result.get("total_regions") and charts._number(items[-1].get("value")):
        name = items[-1].get("region")
    else:
        return None
    at = next((i for i, x in enumerate(drawn) if x.get("region") == name), None)
    if at is None or at < MAX_BARS:
        return None
    rank = drawn[at].get("rank") or items.index(drawn[at]) + 1
    said = f"{name}({rank}위)" if target else f"마지막 {rank}위"
    return at, said


def _bar(
    result: dict, items: list[dict], order: str | None = None, ranked: bool = False
) -> dict | None:
    rows = [
        {"label": i["region"], "value": i["value"]} for i in items if charts._number(i.get("value"))
    ]
    if len(rows) < 2:
        return None
    note = None
    if len(rows) > MAX_BARS and not ranked:
        note = (
            f"전체 {len(rows)}개 지역 중 {MAX_BARS}개만 그렸습니다"
            " (가장 높은 곳과 가장 낮은 곳은 포함)."
        )
        rows = _keep_ends(rows)
    elif len(rows) > MAX_BARS and (named := _named_below(result, items)):
        # 답 문장이 말한 지역이 위에서 자른 막대에 없으면 ('가장 낮은 곳은 세종', '17위')
        # 위에서 하나 덜 그리고 그 지역을 붙인다
        at, said = named
        note = f"전체 {len(rows)}개 지역 중 위에서 {MAX_BARS - 1}개와 {said}만 그렸습니다."
        rows = rows[: MAX_BARS - 1] + [rows[at]]
    elif len(rows) > MAX_BARS:
        note = f"전체 {len(rows)}개 지역 중 위에서 {MAX_BARS}개만 그렸습니다."
        rows = rows[:MAX_BARS]
    year = charts._when(result)
    return {
        "type": "bar",
        "title": charts._title(
            year, result.get("indicator"), charts._sex(result), order and f"({order})"
        ),
        "category": "지역",
        "rows": rows,
        "note": note,
        "map": charts._map(items),
    }


def _age_bands(result: dict) -> dict | None:
    """연령대별 인구: 나이 순서의 막대"""
    rows = [{"label": p["label"], "value": p["count"]} for p in result["parts"]]
    if len(rows) < 2:
        return None
    return {
        "type": "bar",
        "title": charts._title(
            charts._when(result), result.get("region"), result["indicator"], charts._sex(result)
        ),
        "category": "연령대",
        "rows": rows,
        "unit": "명",
    }


def _parts(result: dict) -> dict | None:
    rows = [
        {"label": p["label"], "value": p["share"], "count": p.get("count")}
        for p in result["parts"]
        if charts._number(p.get("share"))
    ]
    if len(rows) < 2:
        return None
    year = charts._when(result)
    notes = []
    # 화면의 나뉜 막대는 항목 합을 막대 전체로 놓고 나눈다. 합이 100%가 아니면 (일부 항목만 ·
    # 겹치는 항목 · 빠진 항목) 비율이 실제와 다르게 보이므로 비율 길이 그대로인 막대로 그린다
    total = sum(r["value"] for r in rows)
    whole = abs(total - 100) <= charts.PARTS_SUM_TOLERANCE
    if not whole:
        notes.append(
            f"항목 비율의 합이 {round(total, 1):g}%로 100%가 아니어서"
            " 나뉜 막대 대신 막대로 그렸습니다."
        )
    pie = None
    if len(rows) > charts.MAX_PARTS or not whole:
        pie = chart_breakdowns._slices(rows) if whole else None
        # 항목이 많으면 비율이 큰 순서의 막대. 지역 막대처럼 MAX_BARS개까지만 그린다
        rows = sorted(rows, key=lambda r: -r["value"])
        if len(rows) > MAX_BARS:
            notes.append(f"전체 {len(rows)}개 항목 중 비율이 큰 {MAX_BARS}개만 그렸습니다.")
            rows = rows[:MAX_BARS]
    return {
        "type": "parts" if whole and len(rows) <= charts.MAX_PARTS else "bar",
        "title": charts._title(
            year, result.get("region"), result.get("indicator"), charts._sex(result)
        ),
        "category": "항목",
        "rows": rows,
        "unit": "%",
        "count_unit": result.get("count_unit") or "명",
        "note": " ".join(notes) or None,
        "pie": pie,
    }


def _categories(result: dict) -> dict | None:
    """한 분류의 칸끼리 견준 값(연령대 · 국적 순위, 남녀 비교, 칸 목록)의 막대.
    나이처럼 차례가 있는 칸은 표 순서대로, 그 밖의 순위는 값이 큰(작은) 순서로 그린다"""
    op = result.get("parts_op") or {}
    if op.get("op") not in ("rank", "compare", "list"):
        return None
    kept = set(op["ranked"]) if op.get("ranked") else None
    rows = [
        {"label": c["label"], "value": c["value"]}
        for c in result["categories"]
        if charts._number(c.get("value")) and (kept is None or c["label"] in kept)
    ]
    if len(rows) < 2:
        return None
    note = None
    ordered = len(rows) <= MAX_BARS and all(charts.ORDERED_LABEL.match(r["label"]) for r in rows)
    if op["op"] == "rank" and not ordered:
        rows.sort(key=lambda r: r["value"] if op.get("low") else -r["value"])
    if len(rows) > MAX_BARS:
        note = f"전체 {len(rows)}개 항목 중 앞의 {MAX_BARS}개만 그렸습니다."
        rows = rows[:MAX_BARS]
    return {
        "type": "bar",
        "title": charts._title(charts._when(result), result.get("region"), result.get("indicator")),
        "category": "항목",
        "rows": rows,
        "note": note,
    }


def _pairs(result: dict) -> dict | None:
    """묶음마다 지역 · 연도가 다른 값 ('2020년 서울' · '2025년 부산')을 막대로. 막대 이름의 시점은
    그 값의 기준 시점이다 ('2026년 10월 말 부산': 연간 값과 섞여 보이지 않게)"""
    parts = result["split"]
    rows = [
        {"label": charts._title(charts._when(p), p.get("region")), "value": p["value"]}
        for p in parts
        if charts._number(p.get("value"))
    ]
    if len(rows) < 2:
        return None
    return {
        "type": "bar",
        "title": charts._title(parts[0].get("indicator"), charts._sex(parts[0])),
        "category": "지역 · 연도",
        "rows": rows,
        "note": None,
        "unit": parts[0].get("unit") or "",
    }


def _by_region(part: dict) -> dict[str, float]:
    items = part.get("values") or part.get("ranking") or []
    return {
        i["region"]: i["value"]
        for i in items
        if isinstance(i.get("region"), str)
        and i["region"] != charts.NATION
        and charts._number(i.get("value"))
    }


def _scatter(result: dict) -> dict | None:
    """두 지표를 여러 지역에서 함께 본 답 ('시도별 고령인구 비율과 합계출산율')을 점으로: 가로축은
    첫 지표, 세로축은 둘째 지표. 단위가 달라도 축이 따로라 한 그래프에 놓을 수 있다"""
    parts = result["split"]
    if len(parts) != 2 or any(p.get("split") or p.get("series") for p in parts):
        return None
    first, second = _by_region(parts[0]), _by_region(parts[1])
    regions = [r for r in first if r in second]
    if len(regions) < charts.MIN_SCATTER_POINTS:
        return None
    names = [charts._title(p.get("indicator"), charts._sex(p)) for p in parts]
    periods = {charts._when(p) for p in parts}
    return {
        "type": "scatter",
        "title": charts._title(
            charts._when(parts[0]) if len(periods) == 1 else None, " · ".join(names)
        ),
        "category": "지역",
        "rows": [{"label": r, "value": None, "values": [first[r], second[r]]} for r in regions],
        "series": names,
        "units": [p.get("unit") or "" for p in parts],
        "unit": "",
        "note": None,
    }
