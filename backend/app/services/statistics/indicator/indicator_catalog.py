"""지표 정의와 별칭, 기본·대체 출처를 확인한다."""

from __future__ import annotations

import re
import tomllib
from functools import lru_cache

from app.core.stats_db import StatsTableMissing
from app.services.statistics import indicators
from app.services.statistics.indicator import indicator_regions, indicator_result


def spec_tables():
    return sorted(
        {
            src["table"]
            for s in indicators.specs().values()
            for src in s.get("sources") or []
            if not src.get("years")
        }
    )


@lru_cache
def specs():
    with open(indicators.NOTES_PATH, "rb") as f:
        return {ind["name"]: ind for ind in tomllib.load(f)["indicators"]}


def spec(indicator):
    name = indicators.canonical_name(indicator or "")
    return indicators.specs().get(name) if name else None


ALT_NOTES = {
    "인구총조사": "인구총조사 기준입니다. 실제로 사는 곳에서 외국인까지 센 인구(11월 1일)라, "
    "주소를 둔 곳에서 내국인만 센 주민등록인구와 값이 다릅니다",
    "장래인구추계": "장래인구추계(중위 추계) 기준입니다. 인구총조사를 바탕으로 7월 1일 인구를 "
    "추정한 값(외국인 포함)이라, 주소를 둔 곳에서 내국인만 센 주민등록인구와 값이 다릅니다",
}


def alt_spec(sp, survey, *, year=None, exact_edition=False):
    alts = [a for a in sp.get("alt_sources") or [] if a.get("survey") == survey]
    editions = [
        a
        for a in alts
        if year is not None and a.get("years") and a["years"][0] <= year <= a["years"][1]
    ]
    alts = editions or ([] if exact_edition else alts)
    if not alts:
        return None
    base = indicators.INDICATORS.get(sp["name"], {})
    out = {
        "name": sp["name"],
        "unit": sp.get("unit") or base.get("unit", ""),
        "kind": sp.get("kind") or base.get("kind"),
        "diff_unit": sp.get("diff_unit") or base.get("diff_unit"),
        "method": "lookup",
        "survey": survey,
        "note": f"{survey} 당시 공표값입니다"
        if editions
        else ALT_NOTES.get(survey, f"{survey} 공표값입니다"),
        "sources": [{k: v for k, v in a.items() if k != "survey"} for a in alts],
    }
    if any(a.get("den_item_id") for a in alts):
        formula = base.get("formula") or sp.get("formula") or ""
        out["formula"] = f"{formula} ({survey} 연령별 인구로 계산)".strip()
        out["note"] = (
            f"{survey} 연령별 인구로 계산했습니다 (비율은 공표되지 않음). "
            + ALT_NOTES[survey].split(". ", 1)[1]
        )
    return out


@lru_cache(maxsize=512)
def _survey_of(tbl_id):
    r = indicators._rows("select survey_name from table_meta where tbl_id = ?", [tbl_id])
    return r[0]["survey_name"] if r and r[0]["survey_name"] else None


def source_surveys(sp):
    names = []
    for s in sp.get("sources") or []:
        try:
            name = indicators._survey_of(s["table"])
        except Exception:
            name = None
        if name and name not in names:
            names.append(name)
    return names


def alt_surveys(sp):
    return list(dict.fromkeys(a["survey"] for a in sp.get("alt_sources") or []))


def _alias_map():
    return {name: ind.get("aliases", []) for name, ind in indicators.specs().items()}


def _exclusions():
    return {name: ind["not_in"] for name, ind in indicators.specs().items() if ind.get("not_in")}


def excluded_phrase(name, text):
    s = indicators._norm(text)
    spans, gaps = _exclusion_spans(text)
    aliases = [
        (m.start(), m.end())
        for n in {indicators._norm(x) for x in [name, *indicators._alias_map().get(name, [])]}
        for m in re.finditer(re.escape(n), s)
    ]
    for ex in spans:
        if ex[2] != name:
            continue
        hit = [al for al in aliases if al[0] < ex[1] and ex[0] < al[1]]
        if not hit or any(not _separated(ex, al, gaps) for al in hit):
            return ex[3]
    return None


def _exclusion_spans(text):
    s = indicators._norm(text)
    found = [
        (m.start(), m.end(), name, n, bool(re.search(r"\s", raw)))
        for name, phrases in indicators._exclusions().items()
        for raw in phrases
        for n in [indicators._norm(raw)]
        for m in re.finditer(re.escape(n), s)
    ]
    if not found:
        return [], set()
    gaps, k = set(), 0
    for i, ch in enumerate(str(text)):
        if ch.isspace():
            continue
        if i and str(text)[i - 1].isspace():
            gaps.add(k)
        k += 1
    try:
        gaps |= {k for a, b, _ in indicator_regions._region_matches(s) for k in (a, b)}
    except StatsTableMissing:
        pass
    return list(dict.fromkeys(found)), gaps


def _separated(ex, alias, gaps):
    if ex[4]:
        return False
    return any(ex[0] < g < ex[1] and not (alias[0] < g < alias[1]) for g in gaps)


def canonical_name(indicator):
    key = indicators._norm(indicator)
    for name, names in indicators._alias_map().items():
        if key in {indicators._norm(n) for n in [name, *names]}:
            return name
    return None


def age_label(band):
    lo, hi = band
    if hi is None:
        return f"{lo}세 이상"
    if lo % 10 == 0 and hi == lo + 9:
        return f"{lo}대"
    if lo == hi:
        return f"{lo}세"
    return f"{lo}~{hi}세"


def _get_indicator(indicator, ages=None):
    name = indicators.canonical_name(indicator)
    if name == "총인구" and ages:
        lo, hi = ages[0]
        label = age_label(ages[0])
        upper = "" if hi is None else f" ~ {hi}세"
        formula = (
            f"주민등록인구 중 {lo}세 인구"
            if lo == hi
            else f"주민등록인구 중 {lo}세{upper or ' 이상'} 인구의 합"
        )
        return f"{label} 인구", {
            "unit": "명",
            "kind": "count",
            "formula": formula,
            "calc": lambda c: c["band"],
            "band": (lo, hi),
        }
    if name == indicators.AGE_SHARE and ages:
        label = age_label(ages[0])
        return f"{label} 인구 비율", {
            "unit": "%",
            "kind": "ratio",
            "formula": f"{label} 인구 ÷ 총인구 × 100",
            "calc": lambda c: indicator_result._div(c["band"], c["total"]),
            "band": tuple(ages[0]),
            "operands": [("band", f"{label} 인구", "명"), ("total", "총인구", "명")],
        }
    if name in indicators.INDICATORS:
        return name, indicators.INDICATORS[name]
    return None, None


def find_in_text(text):
    s = indicators._norm(text)
    where = [i for i, ch in enumerate(str(text)) if not ch.isspace()]

    def one_word(start, end):
        return end - start > 2 or where[end - 1] - where[start] == end - start - 1

    spans = []
    for name, names in indicators._alias_map().items():
        for n in {indicators._norm(x) for x in [name, *names]}:
            spans += [
                (m.start(), m.end(), name)
                for m in re.finditer(re.escape(n), s)
                if one_word(m.start(), m.end())
            ]
    blocked, gaps = _exclusion_spans(text)
    spans = [
        a
        for a in spans
        if not any(
            b[2] == a[2] and b[0] < a[1] and a[0] < b[1] and not _separated(b, a, gaps)
            for b in blocked
        )
    ]
    return [
        a
        for a in spans
        if not any(b[0] <= a[0] and a[1] <= b[1] and b[1] - b[0] > a[1] - a[0] for b in spans)
    ]


def population_spec(question: str) -> dict | None:
    """집계 대상이 특정 조사로 명시된 지표를 찾는다."""
    text = indicators._norm(question)
    names = set()
    for start, end, name in indicators.find_in_text(question):
        s = indicators.specs().get(name) or {}
        if s.get("population_survey") and text[start:end] not in {
            indicators._norm(term) for term in s.get("basis_terms") or []
        }:
            names.add(name)
    return indicators.specs()[next(iter(names))] if len(names) == 1 else None


def kosis_url(tbl_id):
    rows = indicators._rows(
        "select org_id from catalog where tbl_id = ?", [tbl_id]
    ) or indicators._rows("select org_id from table_meta where tbl_id = ?", [tbl_id])
    return indicators.KOSIS_URL.format(org_id=rows[0]["org_id"], tbl_id=tbl_id) if rows else None
