"""지역 이름과 행정구역 변경 이력을 조회 조건으로 해석한다."""

from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from typing import NamedTuple

from app.services.language.josa import josa
from app.services.statistics import indicators
from app.services.statistics.indicator import indicator_components, indicator_result


class RegionSet(NamedTuple):
    """한 덩어리로 보는 지역들 ('수도권' = 서울 · 인천 · 경기): 계산 함수에 지역 이름 대신 준다"""

    name: str
    members: tuple[str, ...]


def member_names(region):
    return list(region.members) if isinstance(region, RegionSet) else [region]


def _merge_components(comps, codes, ind):
    """지역들의 인구 칸을 해마다 더한다. 비율 · 밀도도 더한 칸으로 다시 나눠야 묶음의 값이다.
    지역이 하나라도 빠졌거나 기준 시점이 다른 해는 더하지 않는다"""
    out = {}
    for year in sorted({y for y, _ in comps}):
        each = [comps.get((year, code)) for code in codes]
        if None in each or len({c.get("as_of") for c in each}) > 1:
            continue
        merged = {"year": year, "as_of": each[0].get("as_of"), "month": each[0].get("month")}
        for key in MERGED_CELLS & set().union(*each):
            values = [c.get(key) for c in each]
            merged[key] = None if None in values else sum(values)
        if any(c.get("area_year") for c in each):
            merged["area_year"] = min(c.get("area_year") or year for c in each)
        if ind.get("median"):
            counts = Counter()
            for c in each:
                counts.update(c.get("age_counts") or {})
            merged["median_age"] = indicator_components._median_age(counts)
        out[(year, MERGED)] = merged
    return out


MERGED = "+"  # 더한 지역의 코드 자리


MERGED_CELLS = {
    *("total", "young", "working", "old", "band", "male", "female", "both"),
    *("households", "foreigners", "area"),
}


def _as_one(region, regs, comps, ind):
    """계산할 지역 하나: (코드, 보일 이름, 그 코드로 찾는 칸). 묶음이면 지역들을 더한 칸"""
    if not isinstance(region, RegionSet):
        return regs[0]["region_code"], regs[0]["display"], comps
    return MERGED, region.name, _merge_components(comps, [r["region_code"] for r in regs], ind)


def _all_sido(names):
    kinds = [indicators.resolve_region(n) for n in names]
    return bool(kinds) and all(k["status"] == "ok" and k["kind"] == "시도" for k in kinds)


def in_year(reg, year):
    vf, vt = reg.get("valid_from"), reg.get("valid_to")
    if year is None or ((vf is None or year >= vf) and (vt is None or year <= vt)):
        return reg
    found = indicators._rows(
        """
        select region_code, region_name, kind, sido_code, sido_name, valid_from, valid_to
        from regions where region_name = ? and region_code != ?
          and (valid_from is null or valid_from <= ?) and (valid_to is null or valid_to >= ?)
    """,
        [reg["region_name"], reg["region_code"], year, year],
    )
    if len(found) > 1:
        linked = set()
        for ch in indicators._rows("select region_codes from region_changes"):
            codes = ch["region_codes"].split(",")
            if reg["region_code"] in codes:
                linked.update(codes)
        found = [f for f in found if f["region_code"] in linked]
    if len(found) != 1:
        return reg
    old = {"status": "ok", **found[0], "display": indicator_result._display(found[0])}
    changes = "; ".join(indicators._change_notes(reg["region_code"]))
    old["note"] = f"{year}년 당시에는 {old['display']}이므로 그 값으로 답합니다" + (
        f" ({changes})" if changes else ""
    )
    return old


@lru_cache
def _region_names():
    names = {r["alias"] for r in indicators._rows("select alias from region_aliases")}
    names |= {r["region_name"] for r in indicators._rows("select region_name from regions")}
    names |= set(indicators.AMBIGUOUS_NAMES)
    names -= {"합계", "총계", "전국", "계"}
    return sorted(
        (indicators._norm(n) for n in names if len(indicators._norm(n)) >= 2), key=len, reverse=True
    )


def _region_matches(text):
    taken, found = [], []
    for name in indicators._region_names():
        for m in re.finditer(re.escape(name), text):
            if m.start() and text[m.start() - 1].isdigit():
                continue
            if not any(a < m.end() and m.start() < b for a, b in taken):
                taken.append((m.start(), m.end()))
                found.append((m.start(), m.end(), name))
    return sorted(found)


def find_regions(text):
    return [
        name
        for _, _, name in _region_matches(
            indicators._norm(indicators.localize_region_names(str(text)))
        )
    ]


def region_mentions(text: str) -> list[tuple[int, int, str]]:
    positions = [i for i, char in enumerate(text) if not char.isspace()]
    return [
        (positions[start], positions[end - 1] + 1, name)
        for start, end, name in _region_matches(indicators._norm(text))
    ]


NATIONAL_WORDS = re.compile(
    r"(?<![가-힣])(?:전국|우리\s*나라|대한민국|한국\s*전체"
    r"|국내(?!\s*(?:이동|인구\s*이동))(?!(?:에서)?\s*(?:태어|출생(?!\s*아))))"
    r"(?:의|에서)?(?![가-힣])"
)


def without_national(term):
    rest = " ".join(NATIONAL_WORDS.sub(" ", str(term)).split())
    return rest or str(term)


def _base_name(name):
    return re.sub(r"\((?:계|통합)\)$", "", name or "")


def _change_groups():
    return [
        set(r["region_codes"].split(","))
        for r in indicators._rows("select region_codes from region_changes")
    ]


def _same_place(a, b):
    if _base_name(a["region_name"]) != _base_name(b["region_name"]):
        return False
    if a["region_code"] == b["region_code"]:
        return True
    if a.get("sido_code") and a.get("sido_code") == b.get("sido_code"):
        return True
    pair = {a["region_code"], b["region_code"]}
    return any(pair <= g for g in _change_groups())


def resolve_region(name, year=None, sigungu=False):
    if indicators._norm(name) in indicators.AMBIGUOUS_NAMES:
        return {
            "status": "ambiguous_region",
            "region": name,
            "reason": josa(f"'{name}'", "은는") + " 여러 시도를 가리킵니다. "
            "어느 지역인지 확인이 필요합니다.",
            "candidates": indicators.AMBIGUOUS_NAMES[indicators._norm(name)],
        }
    sql = """
        select distinct r.region_code, r.region_name, r.kind, r.sido_code, r.sido_name,
                        r.valid_from, r.valid_to
        from regions r left join region_aliases a using (region_code)
        where (? in (replace(a.alias, ' ', ''),
                     case when r.region_name like '%(통합)' or r.region_name like '%(계)'
                          then replace(replace(replace(r.region_name, '(통합)', ''), '(계)', ''),
                                       ' ', '') end)
               or r.region_code = ?) {extra}
        order by r.region_code
    """
    key = indicators._norm(indicators.localize_region_names(str(name)))
    found = indicators._rows(sql.format(extra=""), [key, key])
    for suffix in ("시", "군", "구"):
        if not found and not key.endswith(("시", "군", "구", "도")):
            found = indicators._rows(sql.format(extra=""), [key + suffix, key + suffix])
    if not found and key.endswith("도") and len(key) >= 2:
        for base in dict.fromkeys((key[:-1], key)):
            for suffix in ("군", "시"):
                if not found and len(base) >= 1:
                    found = indicators._rows(sql.format(extra=""), [base + suffix, base + suffix])

    parts = str(name).split()
    if not found and len(parts) >= 2:
        sido = indicators.resolve_region(parts[0])
        if sido["status"] == "ok" and sido["kind"] == "시도":
            rest = indicators._norm("".join(parts[1:]))
            found = indicators._rows(
                sql.format(extra="and r.sido_code = ?"), [rest, rest, sido["region_code"]]
            )
            for suffix in ("시", "군", "구"):
                if not found and not rest.endswith(("시", "군", "구")):
                    found = indicators._rows(
                        sql.format(extra="and r.sido_code = ?"),
                        [rest + suffix, rest + suffix, sido["region_code"]],
                    )

    if not found and len(parts) >= 2:
        city = indicators.resolve_region(" ".join(parts[:-1]), year=year)
        if city["status"] == "ok" and city["kind"] == "시군구":
            gu = indicators._norm(parts[-1])
            in_city = "and r.kind = '일반구' and substr(r.region_code, 1, 4) = ?"
            prefix = city["region_code"][:4]
            found = indicators._rows(sql.format(extra=in_city), [gu, gu, prefix])
            if not found and not gu.endswith("구"):
                found = indicators._rows(sql.format(extra=in_city), [gu + "구", gu + "구", prefix])

    if sigungu and len(found) == 1 and found[0]["kind"] == "시도":
        short = indicators._norm(name)
        same = indicators._rows(
            """
            select region_code, region_name, kind, sido_code, sido_name, valid_from, valid_to
            from regions where kind = '시군구' and region_name in (?, ?)
            order by region_code
        """,
            [short + "시", short + "군"],
        )
        if same and found[0]["region_name"] != short:
            if all(s["sido_code"] == found[0]["region_code"] for s in same):
                city = same[0]["region_name"]
                found = [
                    {
                        **found[0],
                        "note": f"지역 '{name}' → {found[0]['region_name']} 전체로 답했습니다 "
                        f"({city}만 보시려면 '{city}'로 질문해 주세요)",
                    }
                ]
            else:
                found = found + same

    if len(found) > 1 and year is not None:
        alive = [
            r
            for r in found
            if (r["valid_from"] is None or year >= r["valid_from"])
            and (r["valid_to"] is None or year <= r["valid_to"])
        ]
        found = [r for r in found if r in alive or not any(_same_place(r, a) for a in alive)]

    if len(found) > 1 and year is None and all(_same_place(r, found[0]) for r in found):
        found = [r for r in found if r["valid_to"] is None] or found

    if len(found) > 1 and len({indicator_result._display(r) for r in found}) == 1:
        # 시도와 그 안의 시군구가 같은 이름이면(세종특별자치시) 고를 것이 없다
        found = [r for r in found if r["kind"] == "시도"][:1] or found

    if not found:
        return {
            "status": "unknown_region",
            "region": name,
            "reason": f"'{name}'에 해당하는 지역을 찾지 못했습니다.",
        }
    if len(found) > 1:
        return {
            "status": "ambiguous_region",
            "region": name,
            "reason": f"'{name}'에 해당하는 지역이 여러 곳입니다. 어느 지역인지 확인이 필요합니다.",
            "candidates": [indicator_result._display(r) for r in found],
        }
    return {"status": "ok", **found[0], "display": indicator_result._display(found[0])}


def _region_notes(regs):
    return [r["note"] for r in regs if r.get("note")]
