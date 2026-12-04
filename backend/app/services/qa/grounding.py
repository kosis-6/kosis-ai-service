"""지역·나이·지표가 질문에 실제로 있는지 확인하고 지역 목록을 읽는 함수."""

import re
from importlib import import_module

from app.services.qa.patterns import (
    AXIS_REGION,
    BY_REGION,
    CITY_RANK,
    COMMON_WORD_REGIONS,
    NATIONAL_NAMES,
    OTHER_AXIS,
)
from app.services.statistics import indicators


def _districts_not_province(question, parsed, fix):
    """질문에서 시군구만 말했는데 그 시도로 넓혀 읽은 지역을 질문의 시군구로 되돌린다
    ('강남구 출생아 수' → 서울특별시). 시도도 따로 말했으면 ('서울과 강남구') 그대로 둔다"""
    if re.search(r"빼고|제외|말고", question):
        return
    names = []
    for n in indicators.find_regions(question):
        if names and _next_to(question, names[-1], n):
            names[-1] = f"{names[-1]} {n}"  # '서울 강남구'의 서울은 강남구가 있는 곳이다
        else:
            names.append(n)
    said = [(n, indicators.resolve_region(n)) for n in names]
    said = [(n, reg) for n, reg in said if reg["status"] == "ok"]
    regions = []
    for r in parsed.get("regions") or []:
        reg = indicators.resolve_region(r)
        code = reg.get("region_code") if reg.get("kind") == "시도" else None
        inside = [n for n, s in said if s["kind"] != "시도" and s.get("sido_code") == code]
        if code and inside and all(s["region_code"] != code for _, s in said):
            regions += inside
        else:
            regions.append(r)
    regions = list(dict.fromkeys(regions))
    if regions != (parsed.get("regions") or []):
        fix("regions", regions, "시도로 넓혀 읽음 → 질문의 시군구")


def _ground_regions(question, parsed, fix):
    if parsed.get("group"):
        return
    _districts_not_province(question, parsed, fix)
    text = indicators._norm(question)
    found = set()
    for name in indicators.find_regions(question):
        reg = indicators.resolve_region(name)
        for c in [reg] if reg["status"] == "ok" else []:
            found |= {c["region_code"], c.get("sido_code")}
        for cand in reg.get("candidates", []):
            found.add(indicators._norm(cand))
    for r in parsed.get("regions") or []:
        if r == "전국" or r in NATIONAL_NAMES or indicators._norm(r) in text:
            continue
        reg = indicators.resolve_region(r)
        codes = {reg.get("region_code"), indicators._norm(reg.get("display", ""))}
        if reg["status"] != "ok" or codes & found:
            continue
        short = re.sub(
            r"(특별자치시|특별자치도|특별시|광역시|시|군|구|도)$", "", reg.get("region_name") or ""
        )
        named = found - {None}
        same_sido = not named or reg.get("sido_code") in named
        spans = indicators.find_in_text(question)
        hits = [m.start() for m in re.finditer(re.escape(short), text)] if len(short) >= 2 else []
        in_indicator = bool(hits) and all(any(a <= i < b for a, b, _ in spans) for i in hits)
        if hits and same_sido and not in_indicator and short not in COMMON_WORD_REGIONS:
            if not named and indicators.resolve_region(short)["status"] == "ambiguous_region":
                fix(
                    "regions",
                    [short if x == r else x for x in parsed["regions"]],
                    "짧은 이름이 여러 지역 → 되묻기",
                )
            continue
        if named and reg.get("sido_code") in named and (m := RANK_WITHIN.search(question)):
            sido = next(
                indicators.resolve_region(n)["region_name"]
                for n in indicators.find_regions(question)
                if indicators.resolve_region(n).get("region_code") == reg.get("sido_code")
            )
            fix("regions", [sido], "질문에 없는 시군구 대신 그 시도 안의 순위")
            fix("type", "rank", "시도 안에서 가장 큰 곳을 물음")
            parsed["level"] = "시군구"
            if top := next((int(g) for g in m.groups() if g), None):
                parsed["top"] = top
            return
        parsed["ungrounded_region"] = r
        return


RANK_WITHIN = re.compile(
    r"(?:가장|제일)\s*(?:\S+\s*){0,2}?(?:큰|많|높|작|적|낮)\S*\s*(?:\S+\s*){0,2}?(\d+)\s*(?:개|곳|군데)"
    r"|(?:상위|하위|top)\s*(\d+)"
    r"|(?:가장|제일)\s*(?:큰|많|높|작|적|낮)",
    re.IGNORECASE,
)


def _rank_in_province(question, parsed, fix):
    if (
        parsed.get("type") not in ("value", "compare", "rank")
        or re.search(r"몇\s*(?:위|등)|등수", question)
        or parsed.get("group")
        or re.search(r"전국|전\s*시도|(?<![가-힣])시도(?:별|마다|\b)|광역시\s*중", question)
        or (OTHER_AXIS.search(question) and not AXIS_REGION.search(question))
    ):
        return
    match = RANK_WITHIN.search(question)
    city = CITY_RANK.search(question)
    size = next((int(n) for n in match.groups() if n), None) if match else None
    if not (size or (match and (city or BY_REGION.search(question)))):
        return
    names = indicators.find_regions(question)
    if len(names) != 1:
        return
    province = indicators.resolve_region(names[0])
    if province.get("kind") != "시도":
        return
    if parsed.get("type") != "rank":
        fix("type", "rank", "시도 안의 지역 순위를 물음")
    if size and size <= 50 and parsed.get("top") != size:
        fix("top", size, "질문의 순위 개수")
    if parsed.get("target"):
        fix("target", None, "특정 지역의 등수를 묻지 않음")
    level = "시" if city else "시군구"
    if parsed.get("level") != level:
        fix("level", level, "질문한 시도 안에서 비교하는 지역 단위")
    if parsed.get("sido") != province["region_name"]:
        fix("sido", province["region_name"], "질문의 순위 범위")
    if parsed.get("regions"):
        fix("regions", [], "시도 안의 지역 순위")


def _full_region_names(question, parsed, fix):
    regions = parsed.get("regions") or []
    if not regions or parsed.get("group"):
        return
    asked = indicators.find_regions(question)
    out = []
    for r in regions:
        short = indicators._norm(r)
        longer = [n for n in asked if n != short and n.startswith(short)]
        if short not in asked and len(longer) == 1:
            if indicators.resolve_region(longer[0]).get("status") == "ok":
                r = longer[0]
        out.append(r)
    # 함께 말한 지역이 모두 시도면 '광주'처럼 시도 · 시군구 둘 다인 이름은 시도로 (값 조회의
    # indicators 규칙과 같다). 추이 · 비교는 지역을 하나씩 조회해 그 규칙이 안 걸리므로 여기서 본다
    for i, r in enumerate(out if len(out) > 1 else []):
        if indicators.resolve_region(r, sigungu=True)["status"] != "ambiguous_region":
            continue
        if indicators._all_sido(o for j, o in enumerate(out) if j != i):
            reg = indicators.resolve_region(r)
            if reg["status"] == "ok" and reg["kind"] == "시도":
                out[i] = reg["region_name"]
    if out != regions:
        fix("regions", out, "질문의 정식 지역 이름")


def _merge_regions(regions, question=None):
    out = []
    for name in regions:
        if out:
            kind = indicators.resolve_region(out[-1]).get("kind")
            if kind in ("시도", "시군구"):
                both = indicators.resolve_region(f"{out[-1]} {name}")
                ok = both["status"] == "ok" and both["kind"] != "시도"
                if kind == "시군구":
                    ok = ok and both["kind"] == "일반구" and _next_to(question, out[-1], name)
                if ok:
                    out[-1] = f"{out[-1]} {name}"
                    continue
        out.append(name)
    return out


def _next_to(question, city, gu):
    if question is None:
        return True
    stem = re.sub(r"시$", "", indicators._norm(city.split()[-1]))
    pattern = re.escape(stem) + "시?" + re.escape(indicators._norm(gu))
    return re.search(pattern, indicators._norm(question)) is not None


_MOVED = {
    "AGE_DEFINED": "app.services.qa.rules.indicator_grounding",
    "AGE_PATTERNS": "app.services.qa.rules.indicator_grounding",
    "BASE_MARK": "app.services.qa.rules.indicator_grounding",
    "BASE_SEX": "app.services.qa.rules.indicator_grounding",
    "BY_DISTRICT": "app.services.qa.rules.region_grounding",
    "CITY_LIST_GROUPS": "app.services.qa.rules.region_grounding",
    "COUNTED_GROUP": "app.services.qa.rules.region_grounding",
    "COUNT_FILLER": "app.services.qa.rules.indicator_grounding",
    "EACH_MEMBER": "app.services.qa.rules.region_grounding",
    "GROUP_TAIL": "app.services.qa.rules.region_grounding",
    "JOINED_BEFORE": "app.services.qa.rules.region_grounding",
    "METROS_BY": "app.services.qa.rules.region_grounding",
    "MULTIPLE_BIRTH": "app.services.qa.rules.indicator_grounding",
    "MULTIPLE_BIRTH_WORDS": "app.services.qa.rules.indicator_grounding",
    "OTHER_UNITS": "app.services.qa.rules.indicator_grounding",
    "PARTICLES": "app.services.qa.rules.indicator_grounding",
    "PEOPLE_ASK": "app.services.qa.rules.indicator_grounding",
    "PLAIN_POPULATION_WORDS": "app.services.qa.rules.indicator_grounding",
    "POPULATION_WORDS": "app.services.qa.rules.indicator_grounding",
    "QUALIFIER_GAP": "app.services.qa.rules.region_grounding",
    "QUALIFIER_TAIL": "app.services.qa.rules.region_grounding",
    "SEX_DEFINED": "app.services.qa.rules.indicator_grounding",
    "SIBLING_JOINER": "app.services.qa.rules.region_grounding",
    "SIDE_BY_SIDE": "app.services.qa.rules.region_grounding",
    "WHOLE_PERIOD": "app.services.qa.rules.region_grounding",
    "_age_bands": "app.services.qa.rules.indicator_grounding",
    "_age_grounded": "app.services.qa.rules.indicator_grounding",
    "_age_population": "app.services.qa.rules.indicator_grounding",
    "_asks_age_population": "app.services.qa.rules.indicator_grounding",
    "_band_spans": "app.services.qa.rules.indicator_grounding",
    "_base_band": "app.services.qa.rules.indicator_grounding",
    "_both_sexes": "app.services.qa.rules.indicator_grounding",
    "_by_group_members": "app.services.qa.rules.region_grounding",
    "_city_list": "app.services.qa.rules.region_grounding",
    "_counts_people": "app.services.qa.rules.indicator_grounding",
    "_district_scope": "app.services.qa.rules.region_grounding",
    "_group_against_others": "app.services.qa.rules.region_grounding",
    "_group_in": "app.services.qa.rules.region_grounding",
    "_guard_indicator": "app.services.qa.rules.indicator_grounding",
    "_population_label": "app.services.qa.rules.indicator_grounding",
    "_qualified_population": "app.services.qa.rules.indicator_grounding",
    "_qualifies": "app.services.qa.rules.region_grounding",
    "_read_region_list": "app.services.qa.rules.region_grounding",
    "_region_list": "app.services.qa.rules.region_grounding",
    "_region_years": "app.services.qa.rules.region_grounding",
    "_says_other_indicator": "app.services.qa.rules.indicator_grounding",
    "_sex_ratio_grounded": "app.services.qa.rules.indicator_grounding",
    "_single_birth": "app.services.qa.rules.indicator_grounding",
    "_with_named_regions": "app.services.qa.rules.region_grounding",
    "age_ratio_indicators": "app.services.qa.rules.indicator_grounding",
    "defined_grounded": "app.services.qa.rules.indicator_grounding",
    "region_group": "app.services.qa.rules.region_grounding",
    "said_groups": "app.services.qa.rules.region_grounding",
    "sex_ratio_indicators": "app.services.qa.rules.indicator_grounding",
    "side_by_side": "app.services.qa.rules.region_grounding",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
