from __future__ import annotations

from app.services.presentation import charts
from app.services.presentation.chart import chart_series


def _slices(rows: list[dict]) -> list[dict]:
    """항목이 많은 구성비의 원그래프 조각: 큰 항목만 두고 나머지는 '그 밖'으로 묶는다."""
    shown = sorted(rows, key=lambda r: -r["value"])[: charts.MAX_PARTS - 1]
    rest = [r for r in rows if r not in shown]
    counts = [r.get("count") for r in rest]
    return [
        *[r for r in rows if r in shown],
        {
            "label": f"그 밖 {len(rest)}개",
            "value": round(sum(r["value"] for r in rest), 2),
            "count": sum(counts) if all(charts._number(c) for c in counts) else None,
        },
    ]


def _survey(result: dict) -> dict | None:
    """조사 문항의 응답 비율: 한 집단은 구성비, 남녀를 나란히 물었으면 묶음 막대."""
    cells = result["categories"]
    if not (names := result["parts_op"].get("sexes")):
        return chart_series._parts({**result, "parts": [{**c, "share": c["value"]} for c in cells]})
    rows = [c for c in cells if all(charts._number(v) for v in c["values"])]
    if len(rows) < 2:
        return None
    return {
        "type": "group",
        "title": charts._title(
            charts._when(result), result.get("indicator"), f"({'·'.join(names)})"
        ),
        "category": "응답",
        "rows": rows,
        "series": names,
        "unit": result.get("unit") or "",
    }


def _indicators(result: dict) -> dict | None:
    """지표마다 나눠 답한 값을 한 그래프로 ('개 보유 가구' · '고양이 보유 가구').

    단위가 같은 지표만 한 축에 놓는다 (명과 %를 한 그래프에 섞지 않는다). 값 하나씩이면 지표별 막대,
    모두 추이면 지표별 꺾은선.
    """
    parts = result["split"]
    units = {p.get("unit") for p in parts}
    if len(parts) < 2 or len(units) != 1 or None in units or any(p.get("split") for p in parts):
        return None
    unit = units.pop()
    regions = {p.get("region") for p in parts}
    where = parts[0].get("region") if len(regions) == 1 else None
    shared_sex = len({charts._sex(p) for p in parts}) == 1
    sex = charts._sex(parts[0]) if shared_sex else None

    def sex_label(p: dict) -> str | None:
        return None if shared_sex else charts._sex(p) or "(전체)"

    if all(p.get("series") for p in parts):
        by_year = [
            {s["year"]: s["value"] if charts._number(s.get("value")) else None for s in p["series"]}
            for p in parts
        ]
        years = sorted({y for values in by_year for y in values})
        rows = [
            {"label": f"{y}", "value": None, "values": [values.get(y) for values in by_year]}
            for y in years
        ]
        if len(rows) < 2 or len(regions) != 1:
            return None
        months = {p.get("month_label") for p in parts}
        month = parts[0].get("month_label") if len(months) == 1 else None
        names = [
            charts._title(
                p.get("indicator"), p.get("month_label") if len(months) > 1 else None, sex_label(p)
            )
            for p in parts
        ]
        return {
            "type": "line",
            "title": charts._title(where, f"{rows[0]['label']}~{rows[-1]['label']}년", month, sex),
            "category": "연도",
            "rows": rows,
            "series": names,
            "unit": unit,
            "crowded": len(names) > charts.MAX_LINES,
        }
    if any(p.get("series") for p in parts) or not all(
        charts._number(p.get("value")) for p in parts
    ):
        return None
    periods = {charts._when(p) for p in parts}
    rows = [
        {
            "label": charts._title(
                charts._when(p) if len(periods) > 1 else None,
                p.get("region") if len(regions) > 1 else None,
                p.get("indicator"),
                sex_label(p),
            ),
            "value": p["value"],
        }
        for p in parts
    ]

    return {
        "type": "bar",
        "title": charts._title(charts._when(parts[0]) if len(periods) == 1 else None, where, sex),
        "category": "지표",
        "rows": rows,
        "note": None,
        "unit": unit,
    }


def _age_split(result: dict) -> dict | None:
    """연령대마다 나눠 답한 값을 한 그래프로 ('10대' · '20대' · '30대' 인구).

    그리는 법은 지표별 값과 같고, 막대의 가로축 이름만 연령대다.
    """
    chart = _indicators(result)
    if chart and chart["type"] == "bar":
        chart["category"] = "연령대"
    return chart


def _region_values(part: dict) -> dict[str, float]:
    items = part.get("values") or part.get("ranking") or []
    return {
        i["region"]: i["value"] for i in items if i.get("region") and charts._number(i.get("value"))
    }


def _summed(men: dict, values: list[float]) -> float | None:
    """남녀를 더한 수.

    사람 수일 때만이다: 비율은 더할 수 없고, 혼인 · 이혼 '건'의 남편 쪽과 아내 쪽은 같은 건이다.
    """
    people = men.get("kind") == "count" and men.get("unit") == "명"
    return sum(values) if people and min(values) >= 0 else None


def _sex_pair(parts: list[dict]) -> tuple[str, list[str]] | None:
    """남녀로 나눈 두 결과의 (지표 이름, [남자 이름, 여자 이름]).

    남녀로 나눈 것이 아니면 None. 성별 '계'가 없는 지표는 성별이 이름에 있다 ('평균 초혼연령(남편)'
    · '평균 초혼연령(아내)').
    """
    if len(parts) != 2 or any(parts[0].get(k) != parts[1].get(k) for k in ("unit", "region")):
        return None
    names = [str(p.get("indicator") or "") for p in parts]
    if names[0] == names[1] and [p.get("sex") for p in parts] == list(charts.SEXES):
        return names[0], list(charts.SEXES.values())
    said = [charts.SEX_IN_NAME.fullmatch(n) for n in names]
    if said[0] and said[1] and said[0][1] == said[1][1]:
        sides = [m[2] for m in said if m]
        if tuple(sides) in (("남편", "아내"), ("남자", "여자")):
            return said[0][1].strip(), sides
    return None


def _sexes(result: dict) -> dict | None:
    """남녀로 나눠 답한 값을 한 그래프로 만든다.

    지역별이면 묶음 막대, 연령대별이면 인구 피라미드, 추이면 꺾은선, 값 하나씩이면 막대 둘로 그린다.
    """
    if (pair := _sex_pair(result["split"])) is None:
        return None
    men, women = result["split"]
    name, names = pair
    if men.get("series") and women.get("series"):
        by_year = [
            {s["year"]: s["value"] if charts._number(s.get("value")) else None for s in p["series"]}
            for p in (men, women)
        ]
        years = sorted({y for values in by_year for y in values})
        if len(years) < 2:
            return None
        return {
            "type": "line",
            "title": charts._title(men.get("region"), name, f"{years[0]}~{years[-1]}년"),
            "category": "연도",
            "rows": [
                {"label": f"{y}", "value": None, "values": [v.get(y) for v in by_year]}
                for y in years
            ],
            "series": names,
            "unit": men.get("unit") or "",
        }
    if charts._when(men) != charts._when(women):
        return None
    if men.get("parts") and women.get("parts"):
        counts = [{x["label"]: x.get("count") for x in p["parts"]} for p in (men, women)]
        labels = list(counts[0])
        if labels != list(counts[1]) or men.get("by") != "age":
            return None
        pairs = [[c[label] for c in counts] for label in labels]
        if len(labels) < 2 or not all(charts._number(v) for pair in pairs for v in pair):
            return None
        return {
            "type": "pyramid",
            "title": charts._title(charts._when(men), men.get("region"), "연령대별 남녀 인구"),
            "category": "연령대",
            "rows": [
                {"label": label, "value": sum(pair), "values": pair}
                for label, pair in zip(labels, pairs, strict=True)
            ],
            "series": names,
            "unit": "명",
        }
    if charts._number(men.get("value")) and charts._number(women.get("value")):
        return {
            "type": "bar",
            "title": charts._title(charts._when(men), men.get("region"), name),
            "category": "성별",
            "rows": [
                {"label": who, "value": p["value"]}
                for who, p in zip(names, (men, women), strict=True)
            ],
            "unit": men.get("unit") or "",
        }
    first, second = _region_values(men), _region_values(women)
    if len(first) < 2 or set(first) != set(second):
        return None
    low = men.get("order") == "낮은 순"
    rows = [
        {"label": r, "value": _summed(men, [first[r], second[r]]), "values": [first[r], second[r]]}
        for r in sorted(first, key=lambda r: first[r] + second[r], reverse=not low)
    ]
    note = None
    if len(rows) > charts.MAX_PAIRS:
        note = (
            f"전체 {len(rows)}개 지역 중 {charts.MAX_PAIRS}개만 그렸습니다"
            " (남녀마다 가장 높은 곳과 가장 낮은 곳은 포함)."
        )
        rows = chart_series._keep_ends(rows, charts.MAX_PAIRS)
    return {
        "type": "group",
        "title": charts._title(charts._when(men), name, f"({'·'.join(names)})"),
        "category": "지역",
        "rows": rows,
        "series": names,
        "unit": men.get("unit") or "",
        "note": note,
    }
