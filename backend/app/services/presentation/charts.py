from __future__ import annotations

import re
from importlib import import_module
from math import isfinite
from typing import Any

from app.services.presentation.chart import chart_breakdowns, chart_series
from app.services.statistics import indicators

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


def build(result: dict | None) -> dict | None:
    if not result or result.get("status") != "ok":
        return None
    if result.get("split") and result.get("split_by") == "pair":
        chart = chart_series._pairs(result)
    elif result.get("split") and result.get("split_by") == "indicator":
        chart = chart_series._scatter(result) or chart_breakdowns._indicators(result)
    elif result.get("split"):
        chart = (
            chart_series._lines(result)
            if result.get("split_by") == "region"
            else chart_breakdowns._sexes(result)
        )
    elif result.get("series"):
        chart = chart_series._line(result)
    elif result.get("values"):
        chart = chart_series._bar(result, result["values"])
    elif result.get("ranking") and result.get("filtered"):
        # 조건 거르기 결과도 지역 목록을 ranking 에 싣지만 순위가 아니다 ('N위' 안내 없이)
        chart = chart_series._bar(result, result["ranking"], result.get("order"))
    elif result.get("ranking"):
        chart = chart_series._bar(result, result["ranking"], result.get("order"), ranked=True)
    elif result.get("parts"):
        bands = result.get("indicator") == indicators.AGE_BANDS
        chart = chart_series._age_bands(result) if bands else chart_series._parts(result)
    elif (result.get("parts_op") or {}).get("survey"):
        chart = chart_breakdowns._survey(result)
    elif result.get("categories"):
        chart = chart_series._categories(result)
    else:
        chart = None
    if chart is None:
        return None
    chart = {"unit": result.get("unit") or "", "note": None, "count_unit": None, **chart}
    for extra in ("map", "pie"):
        if not chart.get(extra):
            chart.pop(extra, None)
    return {**chart, "views": views(chart)}


_MOVED = {
    "MAX_BARS": "app.services.presentation.chart.chart_series",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
