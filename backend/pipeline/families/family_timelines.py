"""통계표 묶음의 시계열을 연결하고 묶음을 생성한다."""

import re
from collections import Counter, defaultdict
from typing import Any

from pipeline import build_families
from pipeline.families import family_members

TIMELINE_ALIASES = {"목적지": "통근통학지"}


def timeline_key(t: dict[str, Any]) -> tuple | None:
    m = re.match(r"^(.*)별\s*([^/별]+)$", t["table_name"])
    if not m:
        return None
    axes_part, measure = m.groups()
    measure = re.sub(r"\(.*?\)|-.*$|–.*$|[\s·]", "", measure)
    axes = set()
    for a in re.split(r"/|,| 및 ", axes_part):
        a = re.sub(r"(별|의)$", "", re.sub(r"[\s·]", "", a))
        if a:
            axes.add(TIMELINE_ALIASES.get(a, a))
    return (t["survey_name"], measure, frozenset(axes))


def link_timelines(rows: list[dict[str, Any]], by_id: dict[str, dict[str, Any]]) -> int:
    fam_years: dict[str, set[int]] = defaultdict(set)
    fam_end: dict[str, int] = defaultdict(int)
    fam_name: dict[str, str] = {}
    key_fams: dict[tuple, set[str]] = defaultdict(set)
    for r in rows:
        t, fid = by_id[r["tbl_id"]], r["family_id"]
        if t["start_year"] and t["end_year"]:
            fam_years[fid].update(range(t["start_year"], t["end_year"] + 1))
            fam_end[fid] = max(fam_end[fid], t["end_year"])
        fam_name.setdefault(fid, r["family_name"])
        k = timeline_key(t)
        if k:
            key_fams[k].add(fid)

    def overlaps(fams: list[str]) -> bool:
        return any(fam_years[a] & fam_years[b] for i, a in enumerate(fams) for b in fams[i + 1 :])

    parent: dict[str, str] = {}

    def find(x: str) -> str:
        while parent.get(x, x) != x:
            x = parent[x]
        return x

    for fams in key_fams.values():
        fams = sorted(fams)
        if len(fams) >= 2 and not overlaps(fams):
            for f in fams[1:]:
                parent[find(f)] = find(fams[0])

    groups: dict[str, list[str]] = defaultdict(list)
    for f in fam_years:
        groups[find(f)].append(f)

    remap: dict[str, str] = {}
    for fams in groups.values():
        if len(fams) < 2 or overlaps(fams):
            continue
        keep = max(fams, key=lambda f: (fam_end[f], f))
        for f in fams:
            remap[f] = keep

    for r in rows:
        if r["family_id"] in remap:
            keep = remap[r["family_id"]]
            r["family_id"], r["family_name"] = keep, fam_name[keep]
    merged = len({f for f, k in remap.items() if f != k})
    print(f"시계열 연결: 패밀리 {merged}개를 다른 패밀리에 합침")
    return merged


def build(tables: list[dict[str, Any]]) -> list[dict[str, Any]]:
    linked, _ = family_members.successors(tables)
    by_id = {t["tbl_id"]: t for t in tables}
    renamed = {
        new: old
        for new, old in linked.items()
        if family_members.edition_name(by_id[new]["table_name"])
        != family_members.edition_name(by_id[old]["table_name"])
    }

    def anchor_name(t: dict[str, Any]) -> str:
        return family_members.edition_name(
            by_id[linked.get(t["tbl_id"], t["tbl_id"])]["table_name"]
        )

    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for t in tables:
        grouped[(t["survey_name"], family_members.name_key(anchor_name(t)))].append(t)
    members = family_members.separate_same_period(grouped)
    splits = family_members.split_members(tables, anchor_name)

    rows = []
    for (survey, _, variant), editions in members.items():
        editions.sort(key=lambda t: (-t["end_year"], t["start_year"], t["tbl_id"]))
        name = anchor_name(editions[0])
        family_name, _, sex = family_members.member_of(name)
        target = (
            family_members.member_of(family_members.edition_name(editions[0]["table_name"]))[1]
            or family_members.member_of(name)[1]
        )
        split = splits.get((survey, family_members.name_key(family_members.without_sex(name))))
        if target is None and split:
            family_name, target = split
        for order, t in enumerate(editions, start=1):
            rows.append(
                {
                    "tbl_id": t["tbl_id"],
                    "survey_name": survey,
                    "family_name": family_name,
                    "target": target,
                    "sex": sex,
                    "edition_order": order,
                    "edition": family_members.edition_label(t["start_year"], t["end_year"]),
                    "renamed_from": renamed.get(t["tbl_id"]),
                    "_variant": variant,
                }
            )

    def family_key(r: dict[str, Any]) -> tuple[str, str, int]:
        return r["survey_name"], family_members.name_key(r["family_name"]), r["_variant"]

    spellings: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for r in rows:
        spellings[family_key(r)][r["family_name"]] += 1
    keys = sorted(spellings, key=lambda k: (k[0], spellings[k].most_common(1)[0][0], k[2]))
    ids = {k: f"FAM_{i:04d}" for i, k in enumerate(keys, start=1)}
    for r in rows:
        k = family_key(r)
        r["family_id"], r["family_name"] = ids[k], spellings[k].most_common(1)[0][0]
    for r in rows:
        del r["_variant"]
    link_timelines(rows, by_id)
    same_member: dict[tuple[str, Any, Any], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        same_member[(r["family_id"], r["target"], r["sex"])].append(r)
    for group in same_member.values():
        group.sort(
            key=lambda r: (
                -by_id[r["tbl_id"]]["end_year"],
                by_id[r["tbl_id"]]["start_year"],
                r["tbl_id"],
            )
        )
        for order, r in enumerate(group, start=1):
            r["edition_order"] = order
    split_families = {r["family_id"] for r in rows if r["target"] is not None}
    for r in rows:
        if r["target"] is None and r["family_id"] in split_families:
            r["target"] = build_families.TOTAL_TARGET
    return sorted(
        rows, key=lambda r: (r["family_id"], r["target"] or "", r["sex"] or "", r["edition_order"])
    )
