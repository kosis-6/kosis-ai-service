from __future__ import annotations

from dataclasses import dataclass, field

from app.core.stats_db import StatsNotLoadedError, StatsTableMissing
from app.services.statistics import indicators, lookup
from app.services.statistics.queries import lookup_prepare

PICK_REASONS = ("no_region_level", "out_of_range")


@dataclass
class Precheck:
    """사전으로 답할 수 있는지 미리 본 결과.

    route 는 dict · dict_alt · dict_population · search 가운데 하나다. search 이면 reason 에
    사전으로 안 되는 까닭을 담는다.
    """

    route: str
    reason: str | None = None
    table: str | None = None
    item: str | list[str] | None = None
    age_codes: list[str] | None = None
    year: int | None = None
    spans: list[tuple[int, int]] = field(default_factory=list)
    source: dict | None = None


def precheck(
    indicator: str,
    regions: list[str],
    y0: int | None,
    y1: int | None,
    *,
    sex: str = "계",
    ages: list[tuple] | None = None,
    survey: str | None = None,
    survey_missing: str | None = None,
) -> Precheck:
    """질문 조건을 사전 출처로 답할 수 있는지 계산 전에 판단한다.

    사전 출처가 조건을 지원하지 않으면 검색으로 넘기고, 못 한다는 결론은 내리지 않는다.

    Args:
        indicator: 지표 이름이나 별칭.
        regions: 지역 이름 목록. 비면 전국.
        y0: 시작 해. 없으면 최신 해.
        y1: 끝 해. 없으면 최신 해.
        sex: 계 · 남 · 여.
        ages: 연령 구간 목록 (예: [(20, 29)]).
        survey: 조사 기준 (예: 인구총조사).
        survey_missing: 물었지만 사전에 대체 출처가 없는 조사 기준 (asked.survey_missing).

    Returns:
        고른 표와 칸, 또는 검색으로 넘기는 까닭.
    """
    sp = indicators.spec(indicator)
    if sp is None:
        return Precheck("search", "not_in_dict")
    if survey_missing and not survey:
        return Precheck("search", "no_survey_source")
    route = "dict"
    if survey:
        alt = indicators.alt_spec(sp, survey, year=y1)
        if alt is None:
            return Precheck("search", "no_survey_source")
        sp, route = alt, "dict_alt"
    elif sp.get("method") == "computed":
        return Precheck("dict_population")
    if sex in lookup.SEX_WORDS and not any(s.get("by_sex") for s in sp["sources"]):
        return Precheck("search", "no_sex_split")
    if ages:
        aged = [s for s in sp["sources"] if s.get("age_dim")]
        if not aged:
            return Precheck("search", "no_age_split")
        sp = {**sp, "sources": aged}
    try:
        return _pick(sp, route, list(regions) or ["전국"], y0, y1, sex, ages)
    except (StatsTableMissing, StatsNotLoadedError):
        return Precheck("search", "missing_data")


def _pick(sp, route, names, y0, y1, sex, ages) -> Precheck:
    """지역 단위 · 연도 · 연령에 맞는 사전 표를 고른다."""
    regs = lookup._resolve(sp, names, y1)
    if isinstance(regs, dict):
        return Precheck("search", "unknown_region")
    level = lookup_prepare._level(regs)
    if not _fitting(sp, level, sex):
        return Precheck("search", "no_region_level")
    if y0 is None or y1 is None:
        latest = _latest_year(sp, names[0], sex)
        if latest is None:
            return Precheck("search", "missing_data", spans=_spans(sp, level, sex))
        y0, y1 = y0 or latest, y1 or latest
    src, err = lookup_prepare._pick(sp, level, y0, y1, sex)
    if err:
        reason = err["status"] if err["status"] in PICK_REASONS else "missing_data"
        return Precheck("search", reason, spans=_spans(sp, level, sex))
    try:
        age_codes = lookup_prepare._ages(src, ages)[0]
    except lookup.AgeMismatch:
        return Precheck("search", "no_age_split")
    return Precheck(
        route,
        table=src["table"],
        item=src.get("item_id"),
        age_codes=age_codes,
        year=y1,
        source=src,
    )


def _latest_year(sp: dict, region: str, sex: str) -> int | None:
    from app.services.calculation.values import trend_values

    last = trend_values._lookup_span(sp, region, sex)[1]
    return None if last in (None, 9999) else last


def _fitting(sp: dict, level: str, sex: str) -> list[dict]:
    """지역 단위와 성별이 맞는 출처 (_pick 과 같은 기준)."""
    out = []
    for s in lookup._sources_for_sex(sp, sex):
        if s.get("national_only") and level != "전국":
            continue
        if lookup.LEVELS[s["level"]] < lookup.LEVELS[level]:
            continue
        if (eff := lookup._effective(s, sex)) is not None:
            out.append(eff)
    return out


def _spans(sp: dict, level: str, sex: str) -> list[tuple[int, int]]:
    """지역 단위와 성별이 맞는 출처마다 자료가 있는 기간을 모은다."""
    spans = (lookup._years(s) for s in _fitting(sp, level, sex))
    return [(lo, hi) for lo, hi in spans if lo is not None and hi is not None]
