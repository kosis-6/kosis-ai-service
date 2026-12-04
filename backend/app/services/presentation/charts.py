import re
from math import isfinite
from typing import Any

from app.services.statistics import indicators

MAX_BARS = 15
MAX_PAIRS = 17  # 남녀 묶음 막대의 지역 수: 시도는 모두 그린다 (지도 보기가 없다)
MAX_PARTS = 6
MAX_LINES = 6  # 겹쳐 그리는 꺾은선 수 (화면의 선 색 수와 같다)
PARTS_SUM_TOLERANCE = 0.5  # 구성비 합이 100%에서 이만큼(%p)까지 벗어나도 반올림으로 본다
MIN_MAP_REGIONS = 3  # 지도로 볼 만한 지역 수
MIN_SCATTER_POINTS = 4  # 두 지표의 관계를 점으로 볼 만한 지역 수

# 보기: 꺾은선 · 막대 · 표 · 원그래프(구성비) · 증감 막대(추이의 늘고 준 값)
# · 산점도(지역별 두 지표) · 지도(시도 · 시군구별 값) · 누적 막대(남녀를 쌓음) · 인구 피라미드
VIEWS = ("line", "bar", "table", "pie", "change", "scatter", "map", "stack", "pyramid")
NATION = "전국"
SEXES = {"남": "남자", "여": "여자"}
ORDERED_LABEL = re.compile(r"\s*\d")  # 차례가 있는 칸: 나이 · 구간 ('25~29세' · '3인')
SEX_IN_NAME = re.compile(r"(.+)\(([가-힣]+)\)")
SIDO_NAMES = frozenset(
    {
        "서울특별시", "부산광역시", "대구광역시", "인천광역시", "광주광역시", "대전광역시",
        "울산광역시", "세종특별자치시", "경기도", "충청북도", "충청남도", "전라남도", "경상북도",
        "경상남도", "제주특별자치도", "강원특별자치도", "전북특별자치도", "전남광주통합특별시",
    }
)  # fmt: skip
SEJONG = "세종특별자치시"  # 시군구가 없어 시군구 단위 결과에도 시도 이름 그대로 나온다


def crowded(chart: dict) -> bool:
    """겹쳐 그리기엔 선이 많은 꺾은선: 지역별 작은 꺾은선으로 그리고 막대 보기는 없다.
    서버가 여기서 정해 차트에 싣고(crowded) 화면은 그 값을 따른다. 값이 없는 차트(이 값이 생기기
    전에 저장된 대화)는 같은 기준으로 센다"""
    if "crowded" in chart:
        return bool(chart["crowded"])
    return chart.get("type") == "line" and len(chart.get("series") or []) > MAX_LINES


def views(chart: dict) -> list[str]:
    """이 차트를 그릴 수 있는 보기. 첫 번째가 기본 보기다. 화면의 보기 버튼도 이 목록을 따른다.
    구성비는 나뉜 막대(bar)나 원그래프(pie)로, 꺾은선은 해마다 늘고 준 값(change)으로도 그린다.
    항목이 많은 구성비의 원그래프는 작은 항목을 묶은 조각(chart의 pie)으로 그린다.
    지역별 꺾은선이 많으면 막대 보기가 없다. 지도는 시도 · 시군구 값이 있는 막대만 (map).
    남녀 묶음 막대는 남녀를 더한 수(행의 value)가 있을 때만 쌓는다. 비율은 더하면 뜻이 없다"""
    kind = chart.get("type")
    if kind == "pyramid":
        return ["pyramid", "bar", "stack", "table"]
    if kind == "group":
        summed = all(_number(r.get("value")) for r in chart.get("rows") or [])
        return ["bar", "stack", "table"] if summed else ["bar", "table"]
    if kind == "scatter":
        return ["scatter", "table"]
    if kind == "parts":
        return ["bar", "pie", "table"]
    if kind == "line":
        return ["line", "change", "table"] if crowded(chart) else ["line", "bar", "change", "table"]
    if chart.get("pie"):
        return ["bar", "pie", "table"]
    return ["bar", "map", "table"] if chart.get("map") else ["bar", "table"]


def view_fits(chart: dict, view: str) -> bool:
    """화면에서 고른 보기로 이 차트를 그릴 수 있는가"""
    return view in views(chart)


def default_view(chart: dict) -> str:
    return views(chart)[0]


def map_level(labels: list[str]) -> str | None:
    """막대 이름이 모두 시도면 '시도', 모두 시군구('경기도 수원시' · 세종)면 '시군구'. 지역이 아닌
    이름(연도 · 항목 · 지표)이 섞이거나 일반구('경기도 수원시 장안구')면 지도로 그리지 않는다"""
    names = [n for n in labels if n != NATION]
    if len(names) < MIN_MAP_REGIONS:
        return None
    if all(n in SIDO_NAMES for n in names):
        return "시도"

    def sigungu(name: str) -> bool:
        head, _, rest = name.partition(" ")
        return name == SEJONG or (head in SIDO_NAMES and bool(rest) and " " not in rest)

    return "시군구" if all(sigungu(n) for n in names) else None


def _map(items: list[dict]) -> dict | None:
    """지역별 값 전체 (막대는 MAX_BARS개로 잘라도 지도는 모든 지역을 칠한다)"""
    rows = [
        {"label": i["region"], "value": i["value"]}
        for i in items
        if _number(i.get("value")) and isinstance(i.get("region"), str) and i["region"] != NATION
    ]
    level = map_level([r["label"] for r in rows])
    return {"level": level, "rows": rows} if level else None


def _title(*parts: Any) -> str:
    return " ".join(str(p) for p in parts if p)


def _when(result: dict) -> str | None:
    if period := result.get("period_label") or result.get("as_of"):
        return period
    return f"{result['year']}년" if result.get("year") else None


def _sex(result: dict) -> str | None:
    sex = result.get("sex")
    return f"({sex})" if sex and sex != "계" else None


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def omission_reason(result: dict | None) -> str | None:
    if not result or result.get("status") != "ok" or result.get("split_by") != "region":
        return None
    parts = result.get("split") or []
    if not parts:
        return None
    first = parts[0]
    for part in parts:
        if part.get("split") or not part.get("series"):
            return "지역별 결과를 하나의 추이 차트로 묶기 어려워 수치로 표시합니다."
        if (
            not part.get("indicator")
            or part.get("unit") is None
            or (part.get("indicator"), part.get("unit"), part.get("sex") or "계")
            != (first.get("indicator"), first.get("unit"), first.get("sex") or "계")
        ):
            return "지역별 지표·단위·성별 기준이 달라 차트는 생략하고 수치를 표시합니다."
        series = part["series"]
        years = [s.get("year") for s in series]
        if any(not isinstance(y, int) or isinstance(y, bool) for y in years) or len(
            set(years)
        ) != len(years):
            return "연도 정보를 하나의 추이로 정렬할 수 없어 차트는 생략하고 수치를 표시합니다."
        if sum(_number(s.get("value")) for s in series) < 2:
            return (
                "지역별로 값이 있는 연도가 2개 이상이어야 하므로 차트는 생략하고 수치를 표시합니다."
            )
    return None


def _line(result: dict) -> dict | None:
    rows = [
        {"label": f"{s['year']}", "value": s["value"] if _number(s.get("value")) else None}
        for s in result["series"]
    ]
    if sum(r["value"] is not None for r in rows) < 2:
        return None
    years = f"{rows[0]['label']}~{rows[-1]['label']}년"
    return {
        "type": "line",
        "title": _title(result.get("region"), result.get("indicator"), _sex(result), years),
        "category": "연도",
        "rows": rows,
    }


def _lines(result: dict) -> dict | None:
    parts = result["split"]
    if omission_reason(result):
        return None
    names = [p.get("region") or "" for p in parts]
    by_year = [
        {s["year"]: s["value"] if _number(s.get("value")) else None for s in p["series"]}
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
        "title": _title(first.get("indicator"), _sex(first), span),
        "category": "연도",
        "rows": rows,
        "series": names,
        "unit": first.get("unit") or "",
        "crowded": len(names) > MAX_LINES,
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
    drawn = [x for x in items if _number(x.get("value"))]  # 막대로 그리는 순서 그대로
    if target := result.get("target"):
        name = target.get("region")
    elif len(items) == result.get("total_regions") and _number(items[-1].get("value")):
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
    rows = [{"label": i["region"], "value": i["value"]} for i in items if _number(i.get("value"))]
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
    year = _when(result)
    return {
        "type": "bar",
        "title": _title(year, result.get("indicator"), _sex(result), order and f"({order})"),
        "category": "지역",
        "rows": rows,
        "note": note,
        "map": _map(items),
    }


def _age_bands(result: dict) -> dict | None:
    """연령대별 인구: 나이 순서의 막대"""
    rows = [{"label": p["label"], "value": p["count"]} for p in result["parts"]]
    if len(rows) < 2:
        return None
    return {
        "type": "bar",
        "title": _title(_when(result), result.get("region"), result["indicator"], _sex(result)),
        "category": "연령대",
        "rows": rows,
        "unit": "명",
    }


def _parts(result: dict) -> dict | None:
    rows = [
        {"label": p["label"], "value": p["share"], "count": p.get("count")}
        for p in result["parts"]
        if _number(p.get("share"))
    ]
    if len(rows) < 2:
        return None
    year = _when(result)
    notes = []
    # 화면의 나뉜 막대는 항목 합을 막대 전체로 놓고 나눈다. 합이 100%가 아니면 (일부 항목만 ·
    # 겹치는 항목 · 빠진 항목) 비율이 실제와 다르게 보이므로 비율 길이 그대로인 막대로 그린다
    total = sum(r["value"] for r in rows)
    whole = abs(total - 100) <= PARTS_SUM_TOLERANCE
    if not whole:
        notes.append(
            f"항목 비율의 합이 {round(total, 1):g}%로 100%가 아니어서"
            " 나뉜 막대 대신 막대로 그렸습니다."
        )
    pie = None
    if len(rows) > MAX_PARTS or not whole:
        pie = _slices(rows) if whole else None
        # 항목이 많으면 비율이 큰 순서의 막대. 지역 막대처럼 MAX_BARS개까지만 그린다
        rows = sorted(rows, key=lambda r: -r["value"])
        if len(rows) > MAX_BARS:
            notes.append(f"전체 {len(rows)}개 항목 중 비율이 큰 {MAX_BARS}개만 그렸습니다.")
            rows = rows[:MAX_BARS]
    return {
        "type": "parts" if whole and len(rows) <= MAX_PARTS else "bar",
        "title": _title(year, result.get("region"), result.get("indicator"), _sex(result)),
        "category": "항목",
        "rows": rows,
        "unit": "%",
        "count_unit": result.get("count_unit") or "명",
        "note": " ".join(notes) or None,
        "pie": pie,
    }


def _slices(rows: list[dict]) -> list[dict]:
    """항목이 많은 구성비의 원그래프 조각: 큰 항목만 두고 나머지는 '그 밖'으로 묶는다"""
    shown = sorted(rows, key=lambda r: -r["value"])[: MAX_PARTS - 1]
    rest = [r for r in rows if r not in shown]
    counts = [r.get("count") for r in rest]
    return [
        *[r for r in rows if r in shown],
        {
            "label": f"그 밖 {len(rest)}개",
            "value": round(sum(r["value"] for r in rest), 2),
            "count": sum(counts) if all(_number(c) for c in counts) else None,
        },
    ]


def _survey(result: dict) -> dict | None:
    """조사 문항의 응답 비율: 한 집단은 구성비, 남녀를 나란히 물었으면 묶음 막대"""
    cells = result["categories"]
    if not (names := result["parts_op"].get("sexes")):
        return _parts({**result, "parts": [{**c, "share": c["value"]} for c in cells]})
    rows = [c for c in cells if all(_number(v) for v in c["values"])]
    if len(rows) < 2:
        return None
    return {
        "type": "group",
        "title": _title(_when(result), result.get("indicator"), f"({'·'.join(names)})"),
        "category": "응답",
        "rows": rows,
        "series": names,
        "unit": result.get("unit") or "",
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
        if _number(c.get("value")) and (kept is None or c["label"] in kept)
    ]
    if len(rows) < 2:
        return None
    note = None
    ordered = len(rows) <= MAX_BARS and all(ORDERED_LABEL.match(r["label"]) for r in rows)
    if op["op"] == "rank" and not ordered:
        rows.sort(key=lambda r: r["value"] if op.get("low") else -r["value"])
    if len(rows) > MAX_BARS:
        note = f"전체 {len(rows)}개 항목 중 앞의 {MAX_BARS}개만 그렸습니다."
        rows = rows[:MAX_BARS]
    return {
        "type": "bar",
        "title": _title(_when(result), result.get("region"), result.get("indicator")),
        "category": "항목",
        "rows": rows,
        "note": note,
    }


def _pairs(result: dict) -> dict | None:
    """묶음마다 지역 · 연도가 다른 값 ('2020년 서울' · '2025년 부산')을 막대로. 막대 이름의 시점은
    그 값의 기준 시점이다 ('2026년 10월 말 부산': 연간 값과 섞여 보이지 않게)"""
    parts = result["split"]
    rows = [
        {"label": _title(_when(p), p.get("region")), "value": p["value"]}
        for p in parts
        if _number(p.get("value"))
    ]
    if len(rows) < 2:
        return None
    return {
        "type": "bar",
        "title": _title(parts[0].get("indicator"), _sex(parts[0])),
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
        if isinstance(i.get("region"), str) and i["region"] != NATION and _number(i.get("value"))
    }


def _scatter(result: dict) -> dict | None:
    """두 지표를 여러 지역에서 함께 본 답 ('시도별 고령인구 비율과 합계출산율')을 점으로: 가로축은
    첫 지표, 세로축은 둘째 지표. 단위가 달라도 축이 따로라 한 그래프에 놓을 수 있다"""
    parts = result["split"]
    if len(parts) != 2 or any(p.get("split") or p.get("series") for p in parts):
        return None
    first, second = _by_region(parts[0]), _by_region(parts[1])
    regions = [r for r in first if r in second]
    if len(regions) < MIN_SCATTER_POINTS:
        return None
    names = [_title(p.get("indicator"), _sex(p)) for p in parts]
    periods = {_when(p) for p in parts}
    return {
        "type": "scatter",
        "title": _title(_when(parts[0]) if len(periods) == 1 else None, " · ".join(names)),
        "category": "지역",
        "rows": [{"label": r, "value": None, "values": [first[r], second[r]]} for r in regions],
        "series": names,
        "units": [p.get("unit") or "" for p in parts],
        "unit": "",
        "note": None,
    }


def _indicators(result: dict) -> dict | None:
    """지표마다 나눠 답한 값을 한 그래프로 ('개 보유 가구' · '고양이 보유 가구'). 단위가 같은
    지표만 한 축에 놓는다 (명과 %를 한 그래프에 섞지 않는다). 값 하나씩이면 지표별 막대, 모두
    추이면 지표별 꺾은선"""
    parts = result["split"]
    units = {p.get("unit") for p in parts}
    if len(parts) < 2 or len(units) != 1 or None in units or any(p.get("split") for p in parts):
        return None
    unit = units.pop()
    regions = {p.get("region") for p in parts}
    where = parts[0].get("region") if len(regions) == 1 else None
    shared_sex = len({_sex(p) for p in parts}) == 1
    sex = _sex(parts[0]) if shared_sex else None

    def sex_label(p: dict) -> str | None:
        return None if shared_sex else _sex(p) or "(전체)"

    if all(p.get("series") for p in parts):
        by_year = [
            {s["year"]: s["value"] if _number(s.get("value")) else None for s in p["series"]}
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
            _title(
                p.get("indicator"), p.get("month_label") if len(months) > 1 else None, sex_label(p)
            )
            for p in parts
        ]
        return {
            "type": "line",
            "title": _title(where, f"{rows[0]['label']}~{rows[-1]['label']}년", month, sex),
            "category": "연도",
            "rows": rows,
            "series": names,
            "unit": unit,
            "crowded": len(names) > MAX_LINES,
        }
    if any(p.get("series") for p in parts) or not all(_number(p.get("value")) for p in parts):
        return None
    periods = {_when(p) for p in parts}
    rows = [
        {
            "label": _title(
                _when(p) if len(periods) > 1 else None,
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
        "title": _title(_when(parts[0]) if len(periods) == 1 else None, where, sex),
        "category": "지표",
        "rows": rows,
        "note": None,
        "unit": unit,
    }


def _region_values(part: dict) -> dict[str, float]:
    items = part.get("values") or part.get("ranking") or []
    return {i["region"]: i["value"] for i in items if i.get("region") and _number(i.get("value"))}


def _summed(men: dict, values: list[float]) -> float | None:
    """남녀를 더한 수. 사람 수일 때만이다: 비율은 더할 수 없고, 혼인 · 이혼 '건'의 남편 쪽과
    아내 쪽은 같은 건이다"""
    people = men.get("kind") == "count" and men.get("unit") == "명"
    return sum(values) if people and min(values) >= 0 else None


def _sex_pair(parts: list[dict]) -> tuple[str, list[str]] | None:
    """남녀로 나눈 두 결과의 (지표 이름, [남자 이름, 여자 이름]). 남녀로 나눈 것이 아니면 None.
    성별 '계'가 없는 지표는 성별이 이름에 있다 ('평균 초혼연령(남편)' · '평균 초혼연령(아내)')"""
    if len(parts) != 2 or any(parts[0].get(k) != parts[1].get(k) for k in ("unit", "region")):
        return None
    names = [str(p.get("indicator") or "") for p in parts]
    if names[0] == names[1] and [p.get("sex") for p in parts] == list(SEXES):
        return names[0], list(SEXES.values())
    said = [SEX_IN_NAME.fullmatch(n) for n in names]
    if said[0] and said[1] and said[0][1] == said[1][1]:
        sides = [m[2] for m in said if m]
        if tuple(sides) in (("남편", "아내"), ("남자", "여자")):
            return said[0][1].strip(), sides
    return None


def _sexes(result: dict) -> dict | None:
    """남 · 여로 나눠 답한 값을 한 그래프로: 지역별이면 묶음 막대, 연령대별이면 인구 피라미드,
    추이면 남녀 꺾은선, 값 하나씩이면 막대 둘"""
    if (pair := _sex_pair(result["split"])) is None:
        return None
    men, women = result["split"]
    name, names = pair
    if men.get("series") and women.get("series"):
        by_year = [
            {s["year"]: s["value"] if _number(s.get("value")) else None for s in p["series"]}
            for p in (men, women)
        ]
        years = sorted({y for values in by_year for y in values})
        if len(years) < 2:
            return None
        return {
            "type": "line",
            "title": _title(men.get("region"), name, f"{years[0]}~{years[-1]}년"),
            "category": "연도",
            "rows": [
                {"label": f"{y}", "value": None, "values": [v.get(y) for v in by_year]}
                for y in years
            ],
            "series": names,
            "unit": men.get("unit") or "",
        }
    if _when(men) != _when(women):
        return None
    if men.get("parts") and women.get("parts"):
        counts = [{x["label"]: x.get("count") for x in p["parts"]} for p in (men, women)]
        labels = list(counts[0])
        if labels != list(counts[1]) or men.get("by") != "age":
            return None
        pairs = [[c[label] for c in counts] for label in labels]
        if len(labels) < 2 or not all(_number(v) for pair in pairs for v in pair):
            return None
        return {
            "type": "pyramid",
            "title": _title(_when(men), men.get("region"), "연령대별 남녀 인구"),
            "category": "연령대",
            "rows": [
                {"label": label, "value": sum(pair), "values": pair}
                for label, pair in zip(labels, pairs, strict=True)
            ],
            "series": names,
            "unit": "명",
        }
    if _number(men.get("value")) and _number(women.get("value")):
        return {
            "type": "bar",
            "title": _title(_when(men), men.get("region"), name),
            "category": "성별",
            "rows": [
                {"label": who, "value": p["value"]}
                for who, p in zip(names, (men, women), strict=True)
            ],
            "unit": men.get("unit") or "",
        }
    first, second = _region_values(men), _region_values(women)
    if len(first) < 2 or set(first) != set(second):
        # 남녀 순위를 각각 몇 곳만 답해 지역이 다르면 한쪽 막대가 빈다: 그리지 않는다
        return None
    low = men.get("order") == "낮은 순"
    rows = [
        {"label": r, "value": _summed(men, [first[r], second[r]]), "values": [first[r], second[r]]}
        for r in sorted(first, key=lambda r: first[r] + second[r], reverse=not low)
    ]
    note = None
    if len(rows) > MAX_PAIRS:
        note = (
            f"전체 {len(rows)}개 지역 중 {MAX_PAIRS}개만 그렸습니다"
            " (남녀마다 가장 높은 곳과 가장 낮은 곳은 포함)."
        )
        rows = _keep_ends(rows, MAX_PAIRS)
    return {
        "type": "group",
        "title": _title(_when(men), name, f"({'·'.join(names)})"),
        "category": "지역",
        "rows": rows,
        "series": names,
        "unit": men.get("unit") or "",
        "note": note,
    }


def build(result: dict | None) -> dict | None:
    if not result or result.get("status") != "ok":
        return None
    if result.get("split") and result.get("split_by") == "pair":
        chart = _pairs(result)
    elif result.get("split") and result.get("split_by") == "indicator":
        chart = _scatter(result) or _indicators(result)
    elif result.get("split"):
        chart = _lines(result) if result.get("split_by") == "region" else _sexes(result)
    elif result.get("series"):
        chart = _line(result)
    elif result.get("values"):
        chart = _bar(result, result["values"])
    elif result.get("ranking") and result.get("filtered"):
        # 조건 거르기 결과도 지역 목록을 ranking 에 싣지만 순위가 아니다 ('N위' 안내 없이)
        chart = _bar(result, result["ranking"], result.get("order"))
    elif result.get("ranking"):
        chart = _bar(result, result["ranking"], result.get("order"), ranked=True)
    elif result.get("parts"):
        bands = result.get("indicator") == indicators.AGE_BANDS
        chart = _age_bands(result) if bands else _parts(result)
    elif (result.get("parts_op") or {}).get("survey"):
        chart = _survey(result)
    elif result.get("categories"):
        chart = _categories(result)
    else:
        chart = None
    if chart is None:
        return None
    chart = {"unit": result.get("unit") or "", "note": None, "count_unit": None, **chart}
    for extra in ("map", "pie"):
        if not chart.get(extra):
            chart.pop(extra, None)
    return {**chart, "views": views(chart)}
