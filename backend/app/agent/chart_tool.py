"""차트 도구 (make_chart). exp/conversation-agent-1205 에서 옮김 (통합판 exp/integrated-1206).

무엇을 · 어떤 모양으로 그릴지는 조회 담당 LLM 이 정하고, 값은 엔진 결과(facts.shown)에서만 가져온다.
엔진 결과 → 화면 차트 모양은 askflow respond._chart, 모양 바꾸기 · 보기 목록은 기존 차트 코드
(charts.views, ask_session.reshape)를 그대로 쓴다.
여러 조회 결과는 연도별 꺾은선끼리, 단위가 같을 때만 한 그래프로 합친다. 못 그리면 이유를 돌려준다.
"""

from __future__ import annotations

import re
from typing import Any

from app.askflow import respond
from app.services import charts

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
    ranked = bool(stored.get("ranks"))
    for s in sorted(shown, key=lambda x: x["from"] in raw):
        # 12/09: 같은 조회에서 따로 나온 형제 결과(연령대마다 · 지역마다)를 먼저 한 그래프로
        family = _family(shown, raw, s)
        if (
            s["from"] not in raw
            and all(len(_cells(x)) == 1 for x in family)
            and any(len(_cells(x)) > 1 for x in shown if x["from"] in raw)
        ):
            # 계산 결과가 값 하나씩(지역마다 추이 요약 등)이고 표 값이 여러 칸이면 표 값을 그린다
            # (12/06 규칙: 값 하나뿐인 계산 결과는 그리지 않고 표 값으로 넘어간다)
            continue
        if len(family) > 1 or _two_part_labels(s) or _months_only(s) or _age_only(s):
            chart = _family_chart(family, ranked)
            if chart:
                return chart
        for kind in ("line", "bar"):
            chart = respond._chart(shown, {"type": kind, "from": s["from"]})  # noqa: SLF001
            if chart:
                chart = _with_siblings(shown, raw, s, chart)
                if len(family) > 1 and not chart.get("series"):
                    note = (
                        f"함께 나온 결과 {len(family)}개 중 하나만 그렸습니다 (나뉜 기준이 셋 이상)"
                    )
                    chart = {**chart, "note": note}
                return chart
    return None


# ---- 12/09: 형제 결과 묶기 -------------------------------------------------------------
COUNT_UNITS = frozenset({"명", "가구", "건", "개", "호", "곳", "쌍"})
AXIS_ORDER = ("period", "region", "label", "_res")  # 겹치는 축은 앞의 것을 남긴다
AXIS_NAME = {"period": "시점", "region": "지역", "label": "항목", "_res": "항목"}
AGE = re.compile(r"\d+\s*(대|세|살|\+)")


def _cells(x: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in x.get("cells") or [] if c.get("value") is not None]


DIGITS = re.compile(r"\d+")
PART = " · "
LEAD_NUM = re.compile(r"^\s*(\d+)")


def _plain(x: dict[str, Any]) -> bool:
    """값 그대로 그릴 수 있는 결과. 검정 · 예측 결과(meta — 값 자리는 0, 내용은 글)와 글로 답하는
    결과(최빈 · 등급 등)는 형제로 묶지 않는다 (12/09: 정규성 검정 둘을 '0.0' 막대로 그림)"""
    return not x.get("meta") and x.get("kind") not in respond.TEXT_KINDS


def _shape(x: dict[str, Any]) -> tuple[frozenset, frozenset, int]:
    """칸 이름(숫자는 지움 — '19세 · 여자' 와 '29세 · 여자' 는 같은 모양) · 시점"""
    cells = _cells(x)
    return (
        frozenset(DIGITS.sub("#", str(c.get("label") or "")) for c in cells),
        frozenset(c.get("period") for c in cells),
        len(cells),  # 상위 5곳과 전체 시도처럼 칸 수가 다르면 형제가 아니다
    )


def _split_labels(cells: list[dict[str, Any]]) -> list[str]:
    """칸 이름이 모두 'A · B' 꼴이면 두 축으로 나눈다 ('19세 · 여자인구수' → 나이 · 성별)"""
    parts = [str(c.get("label") or "").split(PART) for c in cells]
    if len({len(p) for p in parts}) != 1 or len(parts[0]) < 2:
        return ["label"]
    keys = [f"label{i}" for i in range(len(parts[0]))]
    for c, p in zip(cells, parts, strict=True):
        for k, v in zip(keys, p, strict=True):
            c[k] = v.strip()
    return keys


def _months_only(x: dict[str, Any]) -> bool:
    """월별 값만 달라지는 결과 (막대를 값 순이 아니라 시간 순으로 그린다)"""
    cells = _cells(x)
    periods = {c.get("period") for c in cells}
    return (
        len(periods) == len(cells) > 1
        and all(p and p > 9999 for p in periods)
        and len({c.get("region") for c in cells}) == 1
        and len({c.get("label") for c in cells}) == 1
    )


def _age_only(x: dict[str, Any]) -> bool:
    """연령(대)만 달라지는 결과 (막대를 값 순이 아니라 나이 순으로 그린다)"""
    cells = _cells(x)
    labels = [str(c.get("label") or "") for c in cells]
    return (
        len(set(labels)) == len(cells) > 1
        and all(AGE.search(n) and LEAD_NUM.match(n) for n in labels)
        and len({c.get("region") for c in cells}) == 1
        and len({c.get("period") for c in cells}) == 1
    )


def _two_part_labels(x: dict[str, Any]) -> bool:
    """결과 하나의 칸 이름이 'A · B' 꼴이고 A · B 가 모두 여러 가지인가 (나이 × 성별)"""
    parts = [str(c.get("label") or "").split(PART) for c in _cells(x)]
    if len(parts) < 4 or any(len(p) != 2 for p in parts):
        return False
    return len({p[0] for p in parts}) > 1 and len({p[1] for p in parts}) > 1


def _natural(names: list[str]) -> list[str]:
    """모두 숫자로 시작하면 숫자 순 ('19세', '2세' → '2세', '19세'), 아니면 그대로"""
    nums = [LEAD_NUM.match(n) for n in names]
    if all(nums):
        return sorted(names, key=lambda n: int(LEAD_NUM.match(n)[1]))
    return names


def _family(shown: list[dict[str, Any]], raw: set, first: dict[str, Any]) -> list[dict[str, Any]]:
    """first 와 한 그래프에 그릴 형제 결과: 같은 종류(표 값끼리 · 계산 결과끼리) · 같은 단위 ·
    같은 모양(칸 이름 · 시점이 같음). 값 하나짜리 합계처럼 모양이 다른 결과는 묶지 않는다"""
    if not _cells(first) or not _plain(first):
        return [first]
    side, unit, kind, shape = (
        first["from"] in raw,
        first.get("unit") or "",
        first.get("kind"),
        _shape(first),
    )
    return [
        x
        for x in shown
        if (x["from"] in raw) == side
        and (x.get("unit") or "") == unit
        and x.get("kind") == kind
        and _cells(x)
        and _plain(x)
        and _shape(x) == shape
    ]


def _short_names(labels: list[str], unique: bool = True) -> list[str]:
    """결과 이름에서 모두 같은 앞말 · 끝말을 빼고 다른 부분만 ('10대 인구 (…)' → '10대')"""
    words = [str(n).split() for n in labels]
    head = 0
    while all(len(w) > head for w in words) and len({w[head] for w in words}) == 1:
        head += 1
    tail = 0
    while all(len(w) > head + tail for w in words) and len({w[-1 - tail] for w in words}) == 1:
        tail += 1
    short = [" ".join(w[head : len(w) - tail]) for w in words]
    if all(short) and (not unique or len(set(short)) == len(short)):
        return short
    return [str(n) for n in labels]


REGION_TAIL = re.compile(r"(특별자치시|특별자치도|특별시|광역시|도)$")


def _region_words(region: str) -> list[str]:
    """'서울특별시' → ['서울특별시', '서울'] (긴 것부터 지운다)"""
    if not region:
        return []
    last = region.split()[-1]
    short = REGION_TAIL.sub("", last)
    return [w for w in dict.fromkeys([region, last, short]) if len(w) >= 2]


def _result_names(family: list[dict[str, Any]], labels: list[str]) -> list[str]:
    """결과마다 짧은 이름. 지역이 하나뿐인 결과는 이름에서 그 지역을 지운다 ('서울 20대 인구' →
    '20대' — 지역은 지역 축이 맡는다). 지운 이름이 (이름, 지역)으로 갈리지 않으면 지우지 않는다"""
    regions = [{c.get("region") for c in _cells(x)} for x in family]
    stripped = []
    for label, rs in zip(labels, regions, strict=True):
        text = label
        if len(rs) == 1 and (r := next(iter(rs))):
            for w in _region_words(r):
                text = text.replace(w, " ")
        stripped.append(" ".join(text.split()) or label)
    names = _short_names(stripped, unique=False)
    keys = [(n, tuple(sorted(r or "" for r in rs))) for n, rs in zip(names, regions, strict=True)]
    if len(set(keys)) == len(keys):
        return names
    return _short_names(labels)


def _axis_value(c: dict[str, Any], axis: str) -> str:
    if axis == "period":
        return respond._when(c.get("period")) or ""  # noqa: SLF001
    return str(c.get(axis) or "")


def _one_to_one(cells: list[dict[str, Any]], a: str, b: str) -> bool:
    pairs = {(c.get(a), c.get(b)) for c in cells}
    return len(pairs) == len({c.get(a) for c in cells}) == len({c.get(b) for c in cells})


def _decides(cells: list[dict[str, Any]], a: str, b: str) -> bool:
    """a 값을 알면 b 값이 정해지는가 (나이 → 연령대)"""
    seen: dict[Any, Any] = {}
    for c in cells:
        if seen.setdefault(c.get(a), c.get(b)) != c.get(b):
            return False
    return True


def _axes(cells: list[dict[str, Any]], many: bool, label_keys: list[str]) -> list[str]:
    """실제로 달라지는 축. 다른 축과 1:1 로 겹치는 축(지역마다 따로 낸 결과의 결과 축 등)과
    더 잘게 나뉜 축에 딸린 축(각 세가 있으면 연령대 결과 축)은 뺀다"""
    keys = ["period", "region", *label_keys, *(["_res"] if many else [])]
    vary = [k for k in keys if len({c.get(k) for c in cells}) > 1]
    kept: list[str] = []
    for k in vary:
        if not any(_one_to_one(cells, k, other) for other in kept):
            kept.append(k)
    size = {k: len({c.get(k) for c in cells}) for k in kept}
    return [
        k
        for k in kept
        if k != "_res"
        or not any(o != k and size[o] > size[k] and _decides(cells, o, k) for o in kept)
    ]


def _sex_order(names: list[str]) -> list[int] | None:
    """계열이 남 · 여 둘이면 [남 위치, 여 위치]"""
    if len(names) != 2:
        return None
    men = [i for i, n in enumerate(names) if "남" in n and "여" not in n]
    women = [i for i, n in enumerate(names) if "여" in n and "남" not in n]
    return [men[0], women[0]] if len(men) == 1 and len(women) == 1 else None


def _family_chart(family: list[dict[str, Any]], ranked: bool = False) -> dict[str, Any] | None:
    """형제 결과를 한 그래프로. 달라지는 축이 하나면 꺾은선(연도) · 막대, 둘이면 여러 선 꺾은선
    (연도가 있을 때) · 묶은 막대 · 인구 피라미드(남녀 × 연령대 인구). 셋 이상이면 그리지 않는다"""
    labels = [str(x.get("label") or x["from"]) for x in family]
    names = _result_names(family, labels)
    unit = family[0].get("unit") or ""
    cells = [
        {
            **c,
            "_res": name,
            "value": respond._shown_value(c, x.get("kind") or "", unit),  # noqa: SLF001
        }
        for x, name in zip(family, names, strict=True)
        for c in _cells(x)
    ]
    if len(cells) < 2:
        return None
    axes = _axes(cells, len(family) > 1, _split_labels(cells))
    periods = sorted({c.get("period") for c in cells if c.get("period")})
    yearly = bool(periods) and all(p <= 9999 for p in periods)
    base = {"title": _common_title(labels), "unit": unit}
    if len(axes) == 1:
        axis = axes[0]
        if axis == "period" and yearly:
            by = {c["period"]: c["value"] for c in cells}
            rows = [{"label": str(p), "value": by[p]} for p in periods]
            chart = {**base, "type": "line", "category": "연도", "rows": rows, "series": None}
            return {**chart, "views": charts.views(chart)}
        ordered = cells
        if axis == "region" and not ranked:
            ordered = sorted(cells, key=lambda c: -c["value"])
        elif axis == "period":
            ordered = sorted(cells, key=lambda c: c.get("period") or 0)
        elif not ranked:
            order = _natural(list(dict.fromkeys(_axis_value(c, axis) for c in cells)))
            ordered = sorted(cells, key=lambda c: order.index(_axis_value(c, axis)))
        rows = [{"label": _axis_value(c, axis), "value": c["value"]} for c in ordered]
        chart = {**base, "type": "bar", "category": AXIS_NAME.get(axis, "항목"), "rows": rows}
        if axis == "region":
            found = charts._map([{"region": c.get("region"), "value": c["value"]} for c in cells])  # noqa: SLF001
            if found:
                chart["map"] = found
        return {**chart, "views": charts.views(chart)}
    if len(axes) != 2:
        return None
    if "period" in axes and yearly and len(periods) > 1:
        other = next(a for a in axes if a != "period")
        series = list(dict.fromkeys(_axis_value(c, other) for c in cells))
        at = {(c["period"], _axis_value(c, other)): c["value"] for c in cells}
        rows = [
            {"label": str(p), "value": None, "values": [at.get((p, s)) for s in series]}
            for p in periods
        ]
        chart = {
            **base,
            "type": "line",
            "category": "연도",
            "rows": rows,
            "series": series,
            "crowded": len(series) > respond.CROWDED,
        }
        return {**chart, "views": charts.views(chart)}
    # 묶은 막대: 값 가짓수가 적은 축을 계열(색)로, 많은 축을 막대 자리로
    first, second = axes
    counts = {a: len({_axis_value(c, a) for c in cells}) for a in axes}
    series_axis = second if counts[second] <= counts[first] else first
    cat_axis = first if series_axis == second else second
    series = list(dict.fromkeys(_axis_value(c, series_axis) for c in cells))
    cats = list(dict.fromkeys(_axis_value(c, cat_axis) for c in cells))
    if cat_axis != "region" and not ranked:
        cats = _natural(cats)
    at = {(_axis_value(c, cat_axis), _axis_value(c, series_axis)): c["value"] for c in cells}
    summed = unit in COUNT_UNITS
    rows = []
    for cat in cats:
        values = [at.get((cat, s)) for s in series]
        total = sum(values) if summed and all(v is not None for v in values) else None
        rows.append({"label": cat, "value": total, "values": values})
    if cat_axis == "region" and not ranked and summed:
        rows.sort(key=lambda r: -(r["value"] or 0))
    sexes = _sex_order(series)
    ages = all(AGE.search(cat) for cat in cats)
    if sexes and ages and unit == "명" and all(v is not None for r in rows for v in r["values"]):
        chart = {
            **base,
            "type": "pyramid",
            "category": "연령대",
            "rows": [
                {
                    "label": r["label"],
                    "value": r["value"],
                    "values": [r["values"][i] for i in sexes],
                }
                for r in rows
            ],
            "series": ["남자", "여자"],
        }
        return {**chart, "views": charts.views(chart)}
    note = None
    if len(rows) > charts.MAX_PAIRS and not ages:
        note = f"전체 {len(rows)}개 중 {charts.MAX_PAIRS}개만 그렸습니다."
        rows = rows[: charts.MAX_PAIRS]
    category = "연령대" if ages else AXIS_NAME.get(cat_axis, "항목")
    chart = {
        **base,
        "type": "group",
        "category": category,
        "rows": rows,
        "series": series,
        "note": note,
    }
    return {**chart, "views": charts.views(chart)}


def _year_point(stored: dict[str, Any]) -> dict[str, Any] | None:
    """값이 하나뿐인 연도 결과(계산 결과 먼저)를 점 하나짜리 연도 꺾은선으로"""
    shown = stored.get("shown") or []
    raw = set(stored.get("raw") or [])
    for x in sorted(shown, key=lambda x: x["from"] in raw):
        cells = _cells(x)
        if len(cells) == 1 and (p := cells[0].get("period")) and p <= 9999:
            value = respond._shown_value(cells[0], x.get("kind") or "", x.get("unit") or "")  # noqa: SLF001
            return {
                "type": "line",
                "category": "연도",
                "title": x.get("label") or "",
                "unit": x.get("unit") or "",
                "rows": [{"label": str(p), "value": value}],
                "series": None,
            }
    return None


def _region_union(stores: list[tuple[str, dict[str, Any]]]) -> dict[str, Any] | None:
    """여러 턴 결과가 모두 '같은 시점 · 같은 단위 · 같은 종류의 지역 값'이면 한 지역 막대로 합친다.
    결과마다 먼저 그릴 값(계산 결과 먼저, 검정 · 글 결과 빼고) 하나씩. 시점 · 단위 · 칸 이름이
    다르거나
    지역이 없거나 한 곳뿐이면 None (합치지 않고 지금처럼 따로 · 이유를 남긴다)"""
    picked = []
    for _, stored in stores:
        shown = _ranked_as_inputs(stored.get("shown") or [], stored.get("ranks") or {})
        raw = set(stored.get("raw") or [])
        x = next(
            (x for x in sorted(shown, key=lambda x: x["from"] in raw) if _cells(x) and _plain(x)),
            None,
        )
        if x is None:
            return None
        # 한 결과 안에서 지역마다 따로 나온 형제 값(부산 · 대구)도 모두 (12/10: 첫 값만 가져와
        # 대구가
        # 빠짐)
        for y in _family(shown, raw, x):
            picked.append((stored, y))
    if (
        len({x.get("unit") or "" for _, x in picked}) > 1
        or len({x.get("kind") for _, x in picked}) > 1
    ):
        return None
    cells = [c for _, x in picked for c in _cells(x)]
    if len({c.get("period") for c in cells}) != 1 or len({c.get("label") for c in cells}) > 1:
        return None
    by_region: dict[str, dict[str, Any]] = {}
    for c in cells:
        r = c.get("region")
        if not r or (r in by_region and by_region[r].get("value") != c.get("value")):
            return None  # 지역 없음 · 같은 지역에 다른 값
        by_region.setdefault(r, c)
    if len(by_region) < 2:
        return None
    labels = [str(x.get("label") or s.get("label") or "") for s, x in picked]
    merged = {
        **picked[0][1],
        "from": "union",
        "label": _common_title(labels),
        "cells": list(by_region.values()),
    }
    return _family_chart([merged])


def _pooled(stores: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """여러 턴의 결과(각각 값 하나라 따로는 못 그림)를 한 조회처럼 묶는다. 결과 이름이 겹치지
    않게 조회 id 를 붙인다"""
    shown: list[dict[str, Any]] = []
    raw: list[str] = []
    for rid, stored in stores:
        mine = _ranked_as_inputs(stored.get("shown") or [], stored.get("ranks") or {})
        own_raw = set(stored.get("raw") or [])
        for x in mine:
            name = f"{rid}:{x['from']}"
            shown.append({**x, "from": name, "label": x.get("label") or stored.get("label")})
            if x["from"] in own_raw:
                raw.append(name)
    return {"shown": shown, "raw": raw, "ranks": {}}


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
    for x in shown:
        if x is first or (x["from"] in raw) != side:
            continue
        if (x.get("unit") or "") != (first.get("unit") or ""):
            continue
        alone = respond._chart(shown, {"type": "line", "from": x["from"]})  # noqa: SLF001
        if _yearly_line(alone):
            names.append(x["from"])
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
    from app.services.ask_session import reshape  # 무거운 모듈이라 그릴 때만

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
    parts: list[tuple[str, dict[str, Any]]] = []
    points: list[tuple[str, str, dict[str, Any]]] = []
    # 12/09: 따로는 못 그리는 결과(턴마다 값 하나 — '서울 인구' · '부산 인구')가 둘 이상이면
    # 한 조회처럼 묶어 한 그래프로
    singles = [r for r in ids if r in results and _engine_chart(results[r]) is None]
    # 12/09: 따로 못 그리는 값(서울 하나)이 있고 다른 결과가 같은 시점 · 단위의 지역 값(부산 ·
    # 대구)이면
    # 모두 한 지역 막대로 ('셋 다 막대로'에서 서울이 빠져 조회 담당이 두 번 다시 조회하던 것)
    union = (
        _region_union([(r, results[r]) for r in ids if r in results])
        if singles and len(ids) > 1
        else None
    )
    if union is not None:
        parts.append(("", union))
        ids = []
    elif len(singles) > 1:
        chart = _engine_chart(_pooled([(r, results[r]) for r in singles]))
        if chart is not None:
            chart, why = _cut(chart, start, end)
        if chart is not None:
            parts.append(("", chart))
            ids = [r for r in ids if r not in singles]
    for rid in ids:
        stored = results.get(rid)
        if stored is None:
            problems.append(f"{rid}: 이 대화에 없는 결과 id")
            continue
        chart = _engine_chart(stored)
        if chart is None:
            if point := _year_point(stored):
                points.append((rid, stored.get("label") or "", point))
                continue
            problems.append(f"{rid}: 값이 하나뿐이거나 그릴 수치가 없어 그래프로 못 그림")
            continue
        chart, why = _cut(chart, start, end)
        if chart is None:
            problems.append(f"{rid}: {why}")
            continue
        parts.append((stored.get("label") or "", chart))
    # 12/09: 연도 값 하나(2030년 추계 등)는 단위가 같은 연도별 꺾은선이 있으면 그 그래프의
    # 다른 계열로 붙인다 ('추이랑 예측 같이 보여줘'에서 추계 점이 빠지던 것)
    lines = {
        c.get("unit") or ""
        for _, c in parts
        if c.get("type") == "line" and c.get("category") == "연도"
    }
    for rid, name, point in points:
        if (point.get("unit") or "") in lines and spec.get("layout") != "separate":
            parts.append((name, point))
        else:
            problems.append(f"{rid}: 값이 하나뿐이라 함께 그릴 연도별 그래프가 없음")
    if not parts:
        return [], {"charts": [], "notes": [], "problems": problems or ["sources 가 비었습니다"]}

    title = (spec.get("title") or "").strip()
    built: list[dict[str, Any]] = []
    notes: list[str] = []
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
                short = _short_names([n for n, _ in group]) if all(n for n, _ in group) else None
                named = (
                    [(s_, c) for s_, (_, c) in zip(short, group, strict=True)] if short else group
                )
                built.append(_together(named, own or " · ".join(n for n, _ in group if n)))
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
    }
    return shown, observation
