"""질문에 나오는 지역명과 통계표 지역 축의 역할을 찾는다."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.stats_db import StatsTableMissing
from app.services.language import agegroup
from app.services.retrieval import search
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_names, dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_ratio_values
from app.services.table_binding.dynamic.columns import dynamic_labels, dynamic_selection


def table_words(question: str) -> str:
    if dynamic_schema.MOVE_CONTEXT.search(question):
        question = dynamic_schema.SCHOOL_GOING.sub("통학", question)
    return _table_said(dynamic_schema._norm(agegroup.count_digits(question)))


def _table_said(text: str) -> str:
    """일상어를 표의 말로 바꾼다('강아지'는 '개', '출퇴근'은 '통근')."""
    for word, same in dynamic_schema.SAME_WORDS.items():
        text = text.replace(word, same)
    return text


def _is_place_cell(name: str) -> bool:
    n = dynamic_schema._norm(name)
    if n == "전국":
        return True
    try:
        found = [
            f for f in indicators.find_regions(name) if f not in dynamic_schema.NOT_PLACE_WORDS
        ]
    except Exception:
        dynamic_schema.logger.warning("지역 이름 확인 실패 → 지역 칸 검사 건너뜀: %s", name)
        return False
    for f in sorted(found, key=len, reverse=True):
        n = n.replace(f, "")
    return bool(found) and not dynamic_schema.PLACE_REST.sub("", n)


@dataclass(frozen=True)
class PlaceMention:
    name: str
    role: str | None
    phrase: str


def _place_mentions(question: str) -> list[PlaceMention]:
    try:
        mentions = indicators.region_mentions(question)
    except Exception:
        return []
    out = []
    for i, (start, end, name) in enumerate(mentions):
        before = question[:start]
        next_start = mentions[i + 1][0] if i + 1 < len(mentions) else len(question)
        after = dynamic_schema.BIRTHPLACE_AFTER.match(question, end, next_start)
        prefix = dynamic_schema.BIRTHPLACE_BEFORE.search(before)
        role = "birthplace" if after or prefix else None
        if role is None:
            after = dynamic_schema.PLACE_AFTER.match(question, end)
            prefix = dynamic_schema.PLACE_BEFORE.search(before)
            role = "other" if after or prefix else None
        if role:
            end = after.end() if after else end
            while end < len(question) and not question[end].isspace():
                end += 1
        out.append(PlaceMention(name, role, question[prefix.start() if prefix else start : end]))
    return out


def _other_places(question: str) -> list[str]:
    return [mention.name for mention in _place_mentions(question) if mention.role]


def _named_place(cell: str, places: list[str]) -> bool:
    if not places:
        return False
    cell_names = [
        dynamic_schema._norm(f)
        for f in indicators.find_regions(cell)
        if f not in dynamic_schema.NOT_PLACE_WORDS
    ]
    return any(
        c.startswith(p) or p.startswith(c)
        for c in cell_names
        for p in map(dynamic_schema._norm, places)
    )


def _drop_region_words(
    question: str,
    hits: dict[int, list[str]],
    dims: list[dynamic_schema.Dim],
    region_dim: int | None,
    subject: str = "",
) -> dict[int, list[str]]:
    if region_dim is None:
        return hits
    by_no = {d.no: d for d in dims}
    places = _other_places(question)

    def allowed(d: dynamic_schema.Dim | None, code: str) -> bool:
        return (
            d is None
            or d.no == region_dim
            or not _is_place_cell(d.codes[code])
            or _named_place(d.codes[code], places)
        )

    out = {}
    for no, codes in hits.items():
        d = by_no.get(no)
        kept = [c for c in codes if allowed(d, c)]
        if not kept and d is not None:
            kept = [c for c in dynamic_labels._word_hits(question, d, subject) if allowed(d, c)]
        if kept:
            out[no] = kept
    return out


def _place_cell_unasked(
    question: str, d: dynamic_schema.Dim, code: str, region_dim: int | None
) -> bool:
    return (
        region_dim is not None
        and d.no != region_dim
        and code != d.total()
        and _is_place_cell(d.codes[code])
        and not _named_place(d.codes[code], _other_places(question))
    )


def _whole(word: str) -> str:
    """칸 이름 찾기 패턴.

    숫자로 시작하거나 끝나는 칸 이름은 더 긴 수의 일부와 맞추지 않는다 ('3년' 칸이 '2023년'의 끝과
    맞지 않게).
    """
    pattern = re.escape(word)
    if word[:1].isdigit():
        pattern = rf"(?<![\d.]){pattern}"
    if word[-1:].isdigit():
        pattern = rf"{pattern}(?![\d.])"
    return pattern


def _chosen_places(
    plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim], region_dim: int | None
) -> list[tuple[dynamic_schema.Dim, str]]:
    matched = {no: [code] for no, code in plan.matched.items()}
    if plan.multi:
        no, codes, op = plan.multi
        matched[no] = codes if op != "rank" else []
    return [
        (d, d.codes[code])
        for d in dims
        if d.no != region_dim
        for code in matched.get(d.no, [])
        if code != d.total() and _is_place_cell(d.codes[code])
    ]


def _elsewhere(parsed: dict, cells: list[str], mentions: list[PlaceMention]) -> list[str]:
    residences = [m.name for m in mentions if m.role is None]
    regions = parsed.get("regions") or []
    used = [
        r
        for r in regions
        if not _named_place(r, residences) and any(_named_place(c, [r]) for c in cells)
    ]
    return used if used and len(used) < len(regions) else []


def _place_name(
    name: str,
    mentions: list[PlaceMention],
    places: list[str],
    target: str,
    counted: bool,
) -> str:
    if (
        not places
        or not target
        or not dynamic_schema._norm(name).startswith(
            dynamic_schema._norm(dynamic_selection._label_name(places[0]))
        )
    ):
        return name
    phrase = dynamic_selection._label_name(places[0])
    for mention in mentions:
        if mention.role and _named_place(places[0], [mention.name]):
            phrase = mention.phrase
            break
    whole = f"{phrase} {dynamic_selection._label_name(target)}"
    return f"{whole} 수" if counted and not whole.endswith("수") else whole


def _birthplace_axes(
    dims: list[dynamic_schema.Dim], region_dim: int | None, title: str
) -> set[int]:
    axes = {
        d.no for d in dims if d.no != region_dim and dynamic_schema.BIRTHPLACE_AXIS.search(d.name)
    }
    if not axes and region_dim != 0 and dynamic_schema.BIRTHPLACE_AXIS.search(title):
        return {0}
    return axes


LIVES_IN = re.compile(r"\s*(?:에\s*)?(?:사는|살고\s*있는|거주하는|거주자|거주)\s*$")


def _lives_in_asked_region(item: str, parsed: dict) -> bool:
    place = LIVES_IN.sub("", item)
    regions = parsed.get("regions") or []
    return bool(place) and _is_place_cell(place) and _named_place(place, regions)


def _unasked_area(question: str, parsed: dict, slots: dict | None) -> bool:
    """전국을 물었는데 일부 지역만 담은 표인가.

    사용자가 고른 표나 그 지역을 말한 질문은 아니다.
    """
    target = (slots or {}).get("table_target")
    if (slots or {}).get("table_chosen") or parsed.get("regions") or parsed.get("sido"):
        return False
    said = dynamic_schema._norm(question)
    if any(
        dynamic_schema._norm(p) in said
        for p in search.TARGET_PARTS.split(target or "")
        if p.strip()
    ):
        return False
    return search.table_area(target) is not None


def only_region(tbl_id: str, target: str | None) -> str | None:
    """한 지역만 담은 표('서울특별시 총조사인구 총괄')의 그 지역.

    전국 합계 줄이 있으면 None.
    """
    if (
        not target
        or len(search.TARGET_PARTS.split(target)) != 1
        or search.table_area(target) is None
    ):
        return None
    try:
        dims, region_dim, _ = dynamic_indicator.schema(tbl_id)
    except StatsTableMissing:
        return None
    here = next((d for d in dims if d.no == region_dim), None)
    return target if here is not None and here.total() is None else None


def _is_group(group: str | None) -> bool:
    """표가 한 대상('기타 외국인')만 센 것인가 (전체 · 지역이 아닌 대상)."""
    return bool(group) and group != "전체" and search.table_area(group) is None


def _group_name(group: str, name: str, tbl_nm: str, whole: bool) -> str:
    """한 대상만 센 표의 지표 이름.

    칸 이름('외국인')만 쓰면 전체를 센 값으로 읽힌다.
    """
    person = bool(dynamic_names.PERSON_SUBJECT.search(dynamic_schema._norm(group)))
    if whole:
        return (
            f"{group} 수"
            if person
            else f"{dynamic_ratio_values.table_subject(tbl_nm)} 중 {group} 수"
        )
    return (
        f"{group if person else f'{dynamic_ratio_values.table_subject(tbl_nm)}({group})'} 중 {name}"
    )
