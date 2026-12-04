"""출생 시점과 연령 집단을 검색 조건으로 변환한다."""

from __future__ import annotations

import re

from app.services.language import timeref
from app.services.retrieval import slots

COHORT_YEAR = re.compile(
    r"(입국|귀화|출생|혼인|전입|전출)\s*(?:연도|년도)\s*(?:가|이|는|은|:)?\s*((?:19|20)\d{2})\s*년"
)


ENTRY_COHORT_VALUE = r"(?<!\d)((?:19|20)\d{2})\s*년(?:도)?\s*(?:에\s*)?입국"


ENTRY_COHORT_EVENT = re.compile(rf"{ENTRY_COHORT_VALUE}\s*(?:한|했던)")


ENTRY_COHORT_ITEM = re.compile(rf"{ENTRY_COHORT_VALUE}(?:\s*(?:한|했던))?")


def entry_cohort_years(question: str) -> set[int]:
    return {int(y) for axis, y in COHORT_YEAR.findall(question) if axis == "입국"} | {
        int(y) for y in ENTRY_COHORT_EVENT.findall(question)
    }


def cohort_years(question: str) -> set[int]:
    """'입국연도가 2024년', '2024년에 입국한'처럼 분류 값으로 말한 연도."""
    return {int(y) for _, y in COHORT_YEAR.findall(question)} | {
        int(y) for y in ENTRY_COHORT_EVENT.findall(question)
    }


def short_years(question: str) -> set[int]:
    question = timeref.RECENT_N_YEARS.sub(" ", question)
    return {
        (2000 if int(yy) < slots.SHORT_YEAR_PIVOT else 1900) + int(yy)
        for yy in slots.SHORT_YEAR.findall(question)
    }


def _full_year(yy: str) -> int:
    return (2000 if int(yy) < slots.SHORT_YEAR_PIVOT else 1900) + int(yy)


def decades(question: str, today: slots.date | None = None) -> list[tuple[int, int]]:
    today = today or slots.date.today()
    found = [(int(y), part) for y, part in slots.DECADE.findall(question)]
    rest = slots.DECADE.sub(" ", question)
    found += [(_full_year(yy), part) for yy, part in slots.SHORT_DECADE.findall(rest)]
    spans = set()
    for decade, part in found:
        lo, hi = slots.DECADE_PARTS.get(part, (0, 9))
        start, end = decade + lo, decade + hi
        if start <= today.year < end:
            end = today.year
        spans.add((start, end))
    return sorted(spans)


def birth_spans(question: str) -> list[tuple[int, int]]:
    found = [(int(y), bool(dae)) for y, dae in slots.BIRTH_YEAR.findall(question)]
    rest = slots.BIRTH_YEAR.sub(" ", question)
    found += [(_full_year(yy), bool(dae)) for yy, dae in slots.SHORT_BIRTH_YEAR.findall(rest)]
    return sorted({(y, y + 9 if dae else y) for y, dae in found})


def birth_years(question: str) -> set[int]:
    return {y for lo, hi in birth_spans(question) for y in range(lo, hi + 1)}


def birth_ages(spans: list[tuple[int, int]], ref_year: int) -> list[tuple[int, int]]:
    bands = sorted((max(0, ref_year - hi), ref_year - lo) for lo, hi in spans if lo <= ref_year)
    merged = []
    for lo, hi in bands:
        if merged and lo <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    return merged


def birth_expr(question: str) -> str:
    found = slots.BIRTH_YEAR.search(question) or slots.SHORT_BIRTH_YEAR.search(question)
    return found.group(0).strip() if found else ""


def age_label(lo: int, hi: int) -> str:
    return f"{lo}세" if lo == hi else f"{lo}~{hi}세"
