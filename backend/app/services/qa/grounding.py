"""지역·나이·지표가 질문에 실제로 있는지 확인하고 지역 목록을 읽는 함수."""

import re

from app.services.language import agegroup
from app.services.qa import parsing, patterns
from app.services.qa.patterns import (
    AGE_DECADE,
    AGE_DECADE_OVER,
    AGE_DECADE_PART,
    AGE_DECADE_RANGE,
    AGE_DECADE_SPAN,
    AGE_RANGE,
    AGE_SPAN,
    AGE_UNDER,
    AGE_UNDER_EQ,
    AXIS_REGION,
    BY_REGION,
    CHANGE_ASK,
    CITY_RANK,
    COMMON_WORD_REGIONS,
    COUNT_ASK,
    GENDER_WORDS,
    NATIONAL_NAMES,
    OTHER_AXIS,
    OTHER_PEOPLE,
    PCT_ASK,
    PER_BASE_ANY,
    PER_BASE_NUMBER,
    PERIOD_KINDS,
    PREV_YEAR,
    RATIO_ASK,
    REGION_GROUPS,
    SEX_SPLIT,
    SINCE,
    SPAN,
    SUM_WORDS,
)
from app.services.retrieval import slots
from app.services.statistics import indicators, lookup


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


AGE_DEFINED = {
    "고령인구 비율": ([(65, None)], PCT_ASK, None),
    "유소년인구 비율": ([(0, 14)], PCT_ASK, None),
    "노령화지수": ([(0, 14), (65, None)], re.compile(r"몇\s*배|대비"), (0, 14)),
    # 부양비는 15~64세 N명당 부양할 나이의 인구다 ('일하는 연령 100명이 부양하는 노인 수')
    "노년부양비": ([(15, 64), (65, None)], PER_BASE_ANY, (15, 64)),
    "유소년부양비": ([(0, 14), (15, 64)], PER_BASE_ANY, (15, 64)),
    "총부양비": ([(0, 14), (15, 64), (65, None)], PER_BASE_ANY, (15, 64)),
}
PEOPLE_ASK = re.compile(r"인구|몇\s*(명|분)|사람|인원")
OTHER_UNITS = re.compile(r"가구|세대|몇\s*(곳|개|건|집)")
POPULATION_WORDS = re.compile(r"인구|인원|사람|수|명|분|몇|들|[\s()·,~\-]")
AGE_PATTERNS = (
    agegroup.AGE_OVER_UNDER, AGE_RANGE, AGE_SPAN, agegroup.AGE_OVER, AGE_UNDER, AGE_UNDER_EQ,
    AGE_DECADE_SPAN, AGE_DECADE_RANGE, AGE_DECADE_OVER, AGE_DECADE_PART, AGE_DECADE,
)  # fmt: skip


def _age_bands(question):
    bands = {tuple(b) for b in parsing.extract_ages(question)}
    return bands | {(r.lo, r.hi) for r in agegroup.resolve_all(question)}


def _band_spans(question):
    spans = [(a, b, tuple(band)) for a, b, band in parsing.age_spans(question)]
    spans += [(a, b, (r.lo, r.hi)) for a, b, r in agegroup.spans(question)]
    return sorted(spans)


BASE_MARK = re.compile(
    r"\s*(?:이|가|은|는|들)?\s*(?:보다|대비|에\s*비해|에\s*비하면)"
    # 기준 N명: '일하는 연령 100명이 …' · '어린이 100명당 …'
    rf"|\s*(?:인구\s*)?{PER_BASE_NUMBER}\s*명"
)


def _base_band(question):
    for _a, b, band in _band_spans(question):
        if BASE_MARK.match(question, b):
            return band
    return None


def _age_grounded(question, name):
    rule = AGE_DEFINED.get(name)
    if rule is None:
        return False
    bands, ask, base = rule
    if not ask.search(question) or not set(bands) <= _age_bands(question):
        return False
    said = _base_band(question)
    return base is None or said is None or said == base


# 두 성별의 비로 정해지는 지표와 그 기준(분모) 성별: '여성 100명에 남성 몇 명꼴' = 성비
SEX_DEFINED = {"성비": "여"}
BASE_SEX = re.compile(rf"(여성|여자|남성|남자)\s*(?:인구\s*)?{PER_BASE_NUMBER}\s*명")


def _sex_ratio_grounded(question, name):
    base = SEX_DEFINED.get(name)
    if base is None or not _both_sexes(question) or not patterns.asks_per_base(question):
        return False
    said = BASE_SEX.search(question)
    return said is not None and ("여" if said[1] in ("여성", "여자") else "남") == base


def defined_grounded(question, name):
    """이름 대신 지표를 정하는 집단(연령 구간 · 성별)과 값의 꼴(기준 N명당 · 몇 배)을 말했는가"""
    return _age_grounded(question, name) or _sex_ratio_grounded(question, name)


def sex_ratio_indicators(question):
    """질문의 두 성별과 기준 N명으로 정해지는 사전 지표"""
    return {name for name in SEX_DEFINED if _sex_ratio_grounded(question, name)}


def age_ratio_indicators(question):
    """질문의 두 연령 구간과 값의 꼴(기준 N명당 · 몇 배)로 정해지는 사전 지표. 기준 구간이 있는
    지표만 보고, 하나로 정해질 때만 돌려준다"""
    found = {
        name
        for name, (_, _, base) in AGE_DEFINED.items()
        if base is not None and _age_grounded(question, name)
    }
    return found if len(found) == 1 else set()


COUNT_FILLER = frozenset(
    "다 모두 전부 총 합치면 합하면 더하면 대략 약 대충 중 중에 중에서 사는 살고 있는 계신 사시는"
    " 남자 여자 남성 여성 남자애 여자애 사람 인구 주민 인원".split()
)
PARTICLES = re.compile(r"(?:은|는|이|가|을|를|도|의|에|에서|랑|이랑|하고|와|과|들)$")


def _counts_people(question, parsed):
    bands = _band_spans(question)
    m = next((x for x in PEOPLE_ASK.finditer(question) if bands and x.start() >= bands[0][1]), None)
    if m is None:
        return bool(parsed.get("age_group"))
    spans = [s for s in bands if s[1] <= m.start()]
    regions = parsed.get("regions") or []

    def allowed(word):
        bare = PARTICLES.sub("", word) or word
        return any(w in COUNT_FILLER or any(w in r for r in regions) for w in (word, bare))

    if not all(
        allowed(w) for w in re.findall(r"[가-힣A-Za-z]+", question[spans[-1][1] : m.start()])
    ):
        return False
    head = question[: spans[0][0]]
    return all(allowed(w) for w in re.findall(r"([가-힣A-Za-z]+)\s*중(?:에|에서)?\s", head + " "))


def _asks_age_population(question, parsed):
    return bool(
        parsed.get("ages")
        and not PCT_ASK.search(question)
        and not RATIO_ASK.search(question)
        and not OTHER_UNITS.search(question)
        and (PEOPLE_ASK.search(question) or parsed.get("age_group"))
        and _counts_people(question, parsed)
    )


def _population_label(label, regions=()):
    s = label
    for r in regions:
        s = s.replace(r, "")
    for pattern in AGE_PATTERNS:
        s = pattern.sub("", s)
    s = re.sub(r"\d+\s*(세|살)", "", s)
    for word in sorted((w for words, *_ in agegroup.GROUPS for w in words), key=len, reverse=True):
        s = s.replace(word, "")
    return POPULATION_WORDS.sub("", s) == ""


def _age_population(question, parsed, fix):
    if indicators.spec(parsed.get("indicator")) is not None and not parsed.get("unsupported"):
        return
    labels = [x for x in (parsed.get("indicator"), parsed.get("term")) if x]
    regions = parsed.get("regions") or []
    if not _asks_age_population(question, parsed):
        return
    if not all(_population_label(x, regions) for x in labels):
        return
    fix("indicator", "총인구", "연령 구간 인구 수를 물음")
    parsed.pop("unsupported", None)


# 인구 앞에 붙어도 다른 집단을 만들지 않는 말 (범위 · 시점 · 꾸밈)
PLAIN_POPULATION_WORDS = re.compile(
    r"전체|전국|우리나라|대한민국|한국|국내|총|전|현재|지금|요즘|최근|주민등록|주민|등록|거주|사는|"
    r"사람|인원|수|명|의|은|는|이|가|을|를|에|별"
)


def _qualified_population(phrase: str, spans: list[tuple[int, int]]) -> bool:
    """(12/01) 총인구 표현 앞뒤에 다른 집단을 가리키는 말이 남는가 ('장애인 인구'의 '장애인').
    '전체 인구' · '주민등록 인구'처럼 범위 · 꾸밈 말만 남으면 그냥 총인구다"""
    rest = phrase
    for a, b in sorted(spans, reverse=True):
        rest = rest[:a] + " " + rest[b:]
    # 변화 · 순위를 묻는 말('인구 증감률' · '인구 추이')은 집단이 아니라 답의 형태다
    rest = CHANGE_ASK.sub(" ", rest)
    rest = PLAIN_POPULATION_WORDS.sub(" ", rest)
    return any(len(w) >= 2 for w in re.findall(r"[가-힣]+", rest))


def _says_other_indicator(question, parsed):
    if parsed.get("ages") or parsed.get("age_group"):
        return False
    q = indicators._norm(question)
    for phrase in (parsed.get("term"), parsed.get("indicator")):
        if not phrase or not isinstance(phrase, str):
            continue
        p = indicators._norm(phrase)
        if len(p) < 2 or p not in q or re.search(r"\d{4}", p):
            continue
        if parsing.extract_ages(phrase) or agegroup.resolve(phrase):
            continue
        spans = [(a, b) for a, b, n in indicators.find_in_text(phrase) if n == "총인구"]
        if spans and not _qualified_population(p, spans):
            continue
        if indicators.find_regions(phrase):
            continue
        return True
    return False


def _guard_indicator(question, parsed, names, fix):
    sp = indicators.spec(parsed.get("indicator"))
    if sp is None:
        return
    k = lookup.kind_of(sp)
    rest = indicators._norm(question)
    for start, end, name in indicators.find_in_text(question):
        if name == sp["name"]:
            rest = rest[:start] + " " * (end - start) + rest[end:]
    # 'N명당 몇 명' · '100명이 부양하는 노인 몇 명'의 '몇 명'은 기준에 견준 값이다 (건수가 아님)
    asks_count = COUNT_ASK.search(rest) and not patterns.asks_rate(rest)
    ungrounded = (
        sp["method"] == "computed"
        and sp["name"] != "총인구"
        and sp["name"] not in names
        and not defined_grounded(question, sp["name"])
    )
    if (k in ("ratio", "index") and asks_count) or ungrounded:
        if _asks_age_population(question, parsed):
            fix("indicator", "총인구", "연령 구간 인구 수를 물음")
        elif parsed.get("type") == "composition" and "총인구" in names:
            fix("indicator", "총인구", "인구 구성을 물음")
            parsed.pop("unsupported", None)
        elif _both_sexes(question) and not OTHER_PEOPLE.search(question):
            fix("indicator", "총인구", "남녀 인구를 견줌")
        else:
            term = parsed.get("term") or parsed.get("indicator")
            fix("indicator", term, "질문에 근거가 없는 지표")
            parsed["unsupported"] = True


MULTIPLE_BIRTH = "삼태아 이상 출생아 수"
MULTIPLE_BIRTH_WORDS = re.compile(r"둥이|태아|한\s*(?:번|꺼번|배)에|동시에|셋|[세네3-9]\s*명")


def _single_birth(question, parsed, fix):
    """한 번에 여럿 태어났다는 말이 없으면 출생아 수다. 질문 이해가 '3.2kg 이상'의 '이상'을
    '삼태아 이상'으로 읽을 때가 있다"""
    if indicators.canonical_name(parsed.get("indicator") or "") != MULTIPLE_BIRTH:
        return
    if not MULTIPLE_BIRTH_WORDS.search(question):
        fix("indicator", "출생아 수", "한 번에 여럿 태어났다는 말이 없음")


def _both_sexes(question):
    genders = [sex for sex, pattern in GENDER_WORDS.items() if pattern.search(question)]
    return len(genders) == 2 or (not genders and bool(SEX_SPLIT.search(question)))


WHOLE_PERIOD = re.compile(r"추이|흐름|추세|매년|해마다|연도별|년도별")


def _region_years(question, parsed):
    years = {int(y) for y in slots.YEAR.findall(question)} | slots.short_years(question)
    years.update(ref["year"] for ref in parsed.get("time_refs") or [] if "year" in ref)
    if PREV_YEAR.search(question) and len(years) <= 1:
        year = next(iter(years), None)
        if year is None:
            year = indicators._data_years()[1]
        years.update((year - 1, year))
    return sorted(years)


def _read_region_list(question, parsed, fix):
    """해석한 연도와 질문에 나온 지역을 바탕으로 지역별 조회 유형을 정한다."""
    kind = parsed.get("type")
    if kind not in ("value", "compare", "trend", "rank") or not BY_REGION.search(question):
        return False
    if kind == "rank" and parsed.get("target"):
        return False

    named = indicators.find_regions(question)
    scope_ok = len(named) <= 1 and (
        all(indicators.resolve_region(n).get("kind") == "시도" for n in named)
        or _district_scope(question, named)
    )
    years = _region_years(question, parsed)
    whole_period = WHOLE_PERIOD.search(question) or (
        SINCE.search(question) and not SPAN.search(question)
    )
    if len(years) == 2 and scope_ok and not whole_period:
        fix("type", "rank", "지역별 두 해 비교")
        parsed["rank_by"] = "increase"
        parsed["change_from"] = years[0]
        fix("year", years[1], "두 해 중 나중 해")
        parsed["start_year"] = parsed["end_year"] = None
        _region_list(question, parsed, fix, named)
        return True
    if (
        whole_period
        or len(years) > 1
        or any(
            "start" in ref or ref["kind"] in PERIOD_KINDS for ref in parsed.get("time_refs") or []
        )
    ):
        return False
    if kind == "value" or (kind == "compare" and scope_ok):
        fix("type", "rank", "지역별 목록")
    elif kind != "rank" or not (
        parsed.get("regions") or parsed.get("sido") or parsed.get("within")
    ):
        return False
    _region_list(question, parsed, fix, named)
    if years and parsed.get("year") != years[0]:
        fix("year", years[0], "지역별 목록의 연도")
    return False


BY_DISTRICT = re.compile(r"(?<![시군])구\s*(?:별|마다)")


def _district_scope(question, named):
    """질문에 나온 시가 일반구를 두고 있고 구별로 물었으면 그 시를 돌려준다."""
    if not BY_DISTRICT.search(question):
        return None
    for name in named:
        if indicators.districts(name):
            return indicators.resolve_region(name)["display"]
    return None


def _region_list(question, parsed, fix, named=None):
    named = indicators.find_regions(question) if named is None else named
    level = "시도" if re.search(r"시도\s*(별|마다)", question) else "시군구"
    if parsed.get("level") != level:
        fix("level", level, "지역별 목록")
    city = _district_scope(question, named) if level == "시군구" else None
    sido = None
    if level == "시군구" and not city:
        sido = next((n for n in named if indicators.resolve_region(n).get("kind") == "시도"), None)
    if parsed.get("within") != city:
        fix("within", city, "시 안의 구별 목록")
    if parsed.get("sido") != sido:
        fix("sido", sido, "지역별 목록의 범위")
    if parsed.get("regions"):
        fix("regions", [], "지역별 목록")
    if re.search(r"(별|마다)", question) and parsed.get("top"):
        fix("top", None, "지역별 목록은 전체")


GROUP_TAIL = re.compile(r"(?:의|에서|에|은|는|이|가|로|으로|도|만|지역|인구)?(?![가-힣])")


def _group_in(word, question):
    if not word.endswith((" 외", " 밖")):
        return word in question
    return any(GROUP_TAIL.match(question, m.end()) for m in re.finditer(re.escape(word), question))


# 개수를 붙여 부르는 묶음 ('7개 광역시'): 개수를 떼고 같은 이름의 '○○ 전체' 묶음으로 읽는다
COUNTED_GROUP = re.compile(r"\d+\s*(?:개|대)\s*([가-힣]+?)(?=[와과랑및의은는이가을를에도만,·\s]|$)")


def region_group(question):
    """질문의 지역 묶음 → (질문 속 묶음 말, 지역들). 없으면 None"""
    for word, members in REGION_GROUPS.items():
        if _group_in(word, question):
            return word, members
    for m in COUNTED_GROUP.finditer(question):
        if (whole := f"{m[1]} 전체") in REGION_GROUPS:
            return m[0], REGION_GROUPS[whole]
    if METROS_BY.search(question):
        # '광역시별 인구': 광역시 6곳 ('시별'로 읽어 첫 광역시의 구 · 군 순위가 되지 않게)
        return "광역시", REGION_GROUPS["광역시 전체"]
    return None


METROS_BY = re.compile(r"광역시\s*(?:별|마다)")
# 묶음과 그 안의 지역을 나란히 든 말 ('서울과 수도권', '수도권 대비 서울')
SIDE_BY_SIDE = r"\s*(?:와|과|랑|이랑|하고|및|대비|vs\.?|,|·)\s*"
# 묶음을 풀어 한 곳씩 보려는 말
EACH_MEMBER = re.compile(r"각각|각\s*지역|따로|하나씩|한\s*곳씩")


def said_groups(question):
    """질문이 말한 지역 묶음들 [(묶음 말, 지역들)], 말한 순서로. 긴 이름에 든 짧은 이름은 뺀다
    ('비수도권' 안의 '수도권')"""
    spans = [
        (m.start(), m.end(), word, members)
        for word, members in REGION_GROUPS.items()
        for m in re.finditer(re.escape(word), question)
        if not word.endswith((" 외", " 밖")) or GROUP_TAIL.match(question, m.end())
    ]
    whole = [
        s
        for s in spans
        if not any(o[0] <= s[0] and s[1] <= o[1] and o[1] - o[0] > s[1] - s[0] for o in spans)
    ]
    return list({word: (word, members) for _, _, word, members in sorted(whole)}.values())


def side_by_side(question):
    """나란히 견줄 덩어리들 [{"label", "members"}]: 묶음이 둘 이상이거나('수도권과 영남권'),
    묶음과 그 안의 지역을 함께 들었다('서울과 수도권'). 아니면 빈 목록"""
    said = said_groups(question)
    if not said or any(_city_list(word) for word, _ in said):
        return []
    rest = question
    for word, _ in said:
        rest = rest.replace(word, " ")
    inside = {
        indicators.resolve_region(m).get("region_code") for _, members in said for m in members
    }
    named = []
    for name in indicators.find_regions(rest):
        reg = indicators.resolve_region(name)
        if reg["status"] != "ok" or reg.get("kind") == "전국":
            continue
        if reg["region_code"] not in inside or any(
            re.search(rf"{a}{SIDE_BY_SIDE}{b}", question)
            for word, _ in said
            for a, b in ((re.escape(name), re.escape(word)), (re.escape(word), re.escape(name)))
        ):
            named.append(name)
    if len(said) < 2 and not any(
        indicators.resolve_region(n)["region_code"] in inside for n in named
    ):
        return []  # 묶음 하나와 그 밖의 지역은 _group_against_others
    groups = [{"label": word.removesuffix(" 인구"), "members": list(m)} for word, m in said]
    return sorted(
        [*groups, *({"label": n, "members": [n]} for n in named)],
        key=lambda g: question.find(g["label"]),
    )


def _by_group_members(question):
    """'○○별'이 묶음 지역의 단위와 같은가 ('영남권 시도별', '수도권 지역별', '강남3구 구별',
    '광역시별'). 그러면 지역별 목록(전국)이 아니라 묶음 지역끼리 비교. 시도 묶음을 시군구로
    나누는 말('수도권 시군구별')은 아직 계산 길이 없어 여기서 다루지 않는다"""
    if not (group := region_group(question)):
        return False
    if METROS_BY.search(question):
        return True
    if not (m := BY_REGION.search(question)) or not m[1]:
        return False
    kinds = {indicators.resolve_region(r).get("kind") for r in group[1]}
    unit = m[1]
    if kinds == {"시도"}:
        return unit in ("시도", "지역", "시")
    if kinds == {"시군구"}:
        return unit in ("구", "시", "시군", "시군구", "지역")
    return False


# 묶음 앞에 지역을 나란히 든 말 ('서울과 6대 광역시', '서울, 6대 광역시')
JOINED_BEFORE = re.compile(r"^\s*(?:와|과|랑|이랑|하고|및|,|·)\s*$")


def _with_named_regions(question, word, members):
    """묶음 말 밖에서 따로 말한 지역을 묶음에 더한다 ('5대 광역시와 세종' → 5대 광역시 + 세종).
    → (묶음 이름, 지역들). 더한 지역이 있으면 이름은 질문의 그 말('수도권과 강원')이라
    답이 '수도권은 … 강원 기준'처럼 강원을 수도권에 넣지 않는다"""
    at = question.find(word)
    rest = question.replace(word, " ")
    resolved = [(m, indicators.resolve_region(m)) for m in members]
    have = {r.get("region_code") for _, r in resolved}
    parents = {r.get("sido_code") for _, r in resolved if r.get("sido_code")}
    named = []
    for name in indicators.find_regions(rest):
        reg = indicators.resolve_region(name)
        if reg["status"] == "ok" and reg["region_code"] not in have:
            named.append((name, reg))
    # 묶음을 함께 꾸밀 수 있는 상위 시도들 ('경기·경남 특례시'의 경기 · 경남)
    siblings = [n for n, r in named if r.get("kind") == "시도" and r["region_code"] in parents]
    qualifying: set = set()
    added: list[str] = []
    start, end = at, at + len(word)
    for name, reg in named:
        if reg["region_code"] in have:
            continue
        if reg.get("kind") == "전국" and not indicators.NATIONAL_WORDS.search(question):
            # '서울 전체인구와 강남3구'의 '전체'는 전국의 별칭으로 잡히지만 전국을 든 말이 아니다.
            # '전국 · 우리나라'를 말했을 때만 더한다
            continue
        i = question.find(name)
        if name in siblings and _qualifies(question, i, name, at, siblings):
            # 묶음을 꾸미는 상위 시도 ('서울 강남3구', '경기 특례시'): 더하지 않고 그 시도 안의
            # 묶음 지역만 남긴다. 꾸미는 시도가 여럿이면 모두의 지역을 남긴다 ('경기·경남 특례시')
            qualifying.add(reg["region_code"])
            start = min(start, i) if i >= 0 else start
            continue
        have.add(reg["region_code"])
        added.append(name)
        if 0 <= i < at and JOINED_BEFORE.match(question[i + len(name) : at]):
            # '서울과 6대 광역시': 앞에 나란히 든 지역도 이름에 넣는다
            # ('6대 광역시는 서울 … 기준'처럼 서울이 광역시로 보이지 않게)
            start = min(start, i)
        if (i := question.find(name, at)) >= 0:
            end = max(end, i + len(name))
    kept = [m for m, r in resolved if r.get("sido_code") in qualifying] if qualifying else members
    out = [*kept, *added]
    if out == list(members):
        return word, out
    label = question[start:end] if start >= 0 else ""
    return (label if len(label) < len(word) + 12 else word), out


# 상위 시도가 묶음을 꾸미는 말 ('서울 강남3구', '서울의 · 서울 안의 · 서울 내 강남3구'):
# 시도 바로 뒤에 묶음 말이 오고 사이에 이 말만 있을 때. 그 밖의 말이 끼면
# ('서울 전체 인구와 강남3구', '서울 인구 중 강남3구') 서울을 따로 든 것이라 더한다
# (비교 · 비율의 한쪽)
QUALIFIER_TAIL = r"\s*(?:의|안|안의|내|내의|속|속의|에서|에\s*있는)?\s*$"
QUALIFIER_GAP = re.compile(rf"^{QUALIFIER_TAIL}")
# 묶음을 함께 꾸미는 시도들 사이의 말 ('경기·경남 특례시', '경기와 경남 특례시')
SIBLING_JOINER = r"\s*(?:와|과|랑|이랑|하고|및|,|·|ㆍ|/)\s*"


def _qualifies(question, i, name, at, siblings=()):
    """상위 시도 name(질문 위치 i)이 묶음 말(위치 at)을 꾸미나.
    시도가 앞에 있고 사이가 QUALIFIER_GAP 일 때. 사이에 묶음을 함께 꾸미는 다른 상위 시도만
    나란히 있어도 꾸민다 ('경기·경남 특례시'의 경기). '경기와 특례시'처럼 시도와 묶음을 나란히
    든 말은 꾸미는 말이 아니다 (경기도 전체를 따로 든 것)"""
    if i < 0 or at < 0 or i > at:
        return False
    gap = question[i + len(name) : at]
    others = [re.escape(s) for s in siblings if s != name]
    if not others:
        return bool(QUALIFIER_GAP.match(gap))
    chain = rf"^(?:{SIBLING_JOINER}(?:{'|'.join(others)}))*{QUALIFIER_TAIL}"
    return bool(re.match(chain, gap))


# 도시 목록 묶음: '이 도시들'이라는 뜻이라 다른 지역과 함께 물으면 한 곳씩 본다.
# 여기 없는 묶음(권역 · 서울 구 묶음)은 한 덩어리라 합계로 세운다. '7개 광역시'처럼 개수를 붙인
# 말(COUNTED_GROUP)도 도시 목록
CITY_LIST_GROUPS = frozenset(
    {
        "5대 광역시",
        "6대 광역시",
        "지방 광역시",
        "지방광역시",
        "광역시 전체",
        "모든 광역시",
        "광역시 모두",
        "특례시",
        "9개 도",
        "9개도",
    }
)


def _city_list(word):
    return word in CITY_LIST_GROUPS or bool(COUNTED_GROUP.fullmatch(word))


def _group_against_others(parsed, members, regions, label, kind, fix, question=""):
    """묶음과 묶음 밖에서 따로 든 지역을 함께 물은 비교 · 추이 · 비율.
    비교: 묶음을 합계 하나로 세워 따로 든 지역과 견준다 ('서울 전체 인구와 강남3구 인구 비교' →
    강남3구 합계 vs 서울). 이 표시가 없으면 묶음을 풀어 한 곳씩 견줘 판정이 '합산해야 함'으로
    막는다. 비율: '서울 인구 중 강남3구 비율'처럼 따로 든 지역이 묶음의 상위 시도 하나이면
    묶음 합계 ÷ 그 시도.
    → 바뀐 유형"""
    inside = [r for r in regions if r in members]
    others = [r for r in regions if r not in members]
    if not inside or not others:
        return kind
    city_list = _city_list(label)
    if kind == "value" and not SUM_WORDS.search(question):
        # '수도권과 강원 인구': 합을 묻지 않았으면 묶음 합계와 그 지역을 따로 답한다.
        # '수도권과 강원 인구의 합'처럼 합을 물으면 지금처럼 모두 더한 값 하나.
        # 도시 목록('5대 광역시와 세종')은 한 곳씩
        why = "한 곳씩" if city_list else f"'{label}' 합계와 따로 든 지역"
        fix("type", "compare", f"묶음과 다른 지역을 함께 물음 ({why})")
        kind = "compare"
    if city_list:
        return kind  # 한 곳씩 비교 (묶음 합계를 세우지 않음 · 비율로 바꾸지 않음)
    if kind in ("compare", "trend"):
        parsed["groups"] = [
            {"label": label, "members": inside},
            *({"label": r, "members": [r]} for r in others),
        ]
        return kind
    return kind
