"""통계표의 묶음 이름과 수록 범위별 유형을 결정한다."""

import re
from collections import Counter, defaultdict
from typing import Any

from pipeline import build_families


def edition_name(table_name: str) -> str:
    name = build_families.EDITION_REVISION.sub("", build_families.EDITION_YEAR.sub("", table_name))
    return re.sub(r"\s+", " ", name).strip()


def name_key(name: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]|및|의|별", "", name)


def member_of(name: str) -> tuple[str, str | None, str | None]:
    sex = build_families.SEX_MEMBER.search(name)
    if not sex:
        return name, None, None
    base = build_families.SEX_MEMBER.sub("", name).strip()
    family, _, target = base.rpartition("-")
    if not family:
        return base, build_families.TOTAL_TARGET, sex.group(1)
    return family.strip(), target.strip(), sex.group(1)


def without_sex(name: str) -> str:
    return re.sub(r"\s+", " ", build_families.SEX_MEMBER.sub("", name)).strip()


def strip_region(name: str) -> str:
    n = build_families.SIDO.sub("", name)
    n = re.sub(r"\(\s*[,\s-]*", "(", n)
    n = re.sub(r"[,\s]*\)", ")", n)
    n = re.sub(r"\(\s*\)", "", n)
    return re.sub(r"\s+", " ", n).strip()


def region_label(name: str) -> str:
    return "·".join(dict.fromkeys(m.group(0) for m in build_families.SIDO.finditer(name)))


def _names(items: list[dict[str, Any]] | None) -> tuple[str, ...]:
    return tuple(sorted(i["name"] for i in items or []))


def split_members(
    tables: list[dict[str, Any]], member_name: Any
) -> dict[tuple[str, str], tuple[str, str]]:
    out: dict[tuple[str, str], tuple[str, str]] = {}

    by_prefix: dict[tuple[Any, ...], set[str]] = defaultdict(set)
    for t in tables:
        name = without_sex(member_name(t))
        prefix, sep, suffix = name.rpartition("-")
        if sep and prefix.strip() and not build_families.REGION_LEVEL_SUFFIX.match(suffix):
            key = (t["survey_name"], name_key(prefix), _names(t.get("classifications")))
            by_prefix[key].add(name)
    for (survey, _, _), names in by_prefix.items():
        if len({name_key(n) for n in names}) < 2:
            continue
        for n in names:
            prefix, _, suffix = n.rpartition("-")
            out[(survey, name_key(n))] = (prefix.strip(), suffix.strip())

    by_shape: dict[tuple[Any, ...], set[str]] = defaultdict(set)
    for t in tables:
        folder = ((t.get("path_texts") or [""])[0]).rsplit(" > ", 1)[0]
        key = (t["survey_name"], folder, t["start_year"], t["end_year"],
               _names(t.get("classifications")), _names(t.get("items")))  # fmt: skip
        by_shape[key].add(without_sex(member_name(t)))
    for (survey, *_), names in by_shape.items():
        if len({name_key(n) for n in names}) < 2 or not all(
            build_families.SIDO.search(n) for n in names
        ):
            continue
        if len({name_key(strip_region(n)) for n in names}) != 1:
            continue
        for n in names:
            out.setdefault((survey, name_key(n)), (strip_region(n), region_label(n)))
    return unify_region_labels(out)


NEW_SIDO = {"세종"}


def unify_region_labels(
    splits: dict[tuple[str, str], tuple[str, str]],
) -> dict[tuple[str, str], tuple[str, str]]:
    by_family: dict[tuple[str, str, frozenset[str]], set[str]] = defaultdict(set)
    for (survey, _), (family, label) in splits.items():
        parts = frozenset(label.split("·"))
        by_family[(survey, name_key(family), parts - NEW_SIDO)].add(label)
    out = {}
    for (survey, key), (family, label) in splits.items():
        parts = frozenset(label.split("·"))
        labels = by_family[(survey, name_key(family), parts - NEW_SIDO)]
        out[(survey, key)] = (family, max(labels, key=lambda v: (len(v.split("·")), v)))
    return out


def separate_same_period(
    grouped: dict[tuple[str, str], list[dict[str, Any]]],
) -> dict[tuple[str, str, int], list[dict[str, Any]]]:
    out: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for (survey, key), ts in grouped.items():
        periods = Counter((t["start_year"], t["end_year"]) for t in ts)
        shapes: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
        for t in ts:
            shapes[_names(t.get("classifications"))].append(t)
        if max(periods.values()) == 1 or len(shapes) == 1:
            out[(survey, key, 0)] = ts
            continue
        for i, shape in enumerate(sorted(shapes)):
            out[(survey, key, i)] = shapes[shape]
    return out


def edition_label(start_year: int, end_year: int) -> str:
    return str(start_year) if start_year == end_year else f"{start_year}~{end_year}"


def class_ids(t: dict[str, Any]) -> list[str]:
    return sorted(c.get("id") or c["name"] for c in t.get("classifications") or [])


def age_base(name: str) -> set[str]:
    """표명 괄호 안의 집계 나이를 찾는다.

    Returns:
        집계 나이 집합('(15세이상,내국인)'이면 {'15세이상'}).
    """
    inside = " ".join(re.findall(r"\(([^()]*)\)", name))
    return {re.sub(r"\s", "", a) for a in build_families.AGE_BASE.findall(inside)}


def census_2020_id(t: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> str | None:
    """2025년 표본 표의 2020년판.

    나누는 축의 수나 집계 나이가 바뀐 표는 다른 표로 둔다.
    """
    m = build_families.CENSUS_2025_ID.fullmatch(t["tbl_id"])
    old = by_id.get(f"{m[1]}20{m[2]}") if m else None
    if (
        old is None
        or old["survey_name"] != t["survey_name"]
        or len(old.get("classifications") or []) != len(t.get("classifications") or [])
        or age_base(old["table_name"]) != age_base(t["table_name"])
    ):
        return None
    return old["tbl_id"]


def successors(tables: list[dict[str, Any]]) -> tuple[dict[str, str], list[tuple[str, str]]]:
    by_id = {t["tbl_id"]: t for t in tables}
    linked, unsure = {}, []
    for t in tables:
        if old_id := census_2020_id(t, by_id):
            linked[t["tbl_id"]] = old_id
            continue
        m = build_families.SUCCESSOR_ID.fullmatch(t["tbl_id"])
        old = by_id.get(m.group(1)) if m else None
        if old is None or old["survey_name"] != t["survey_name"]:
            continue
        if class_ids(old) == class_ids(t):
            linked[t["tbl_id"]] = old["tbl_id"]
        else:
            unsure.append((old["tbl_id"], t["tbl_id"]))
    return linked, unsure
