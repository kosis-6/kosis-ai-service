"""지표가 질문에서 요구한 대상과 조건에 맞는지 확인한다."""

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
    CHANGE_ASK,
    COUNT_ASK,
    GENDER_WORDS,
    OTHER_PEOPLE,
    PCT_ASK,
    PER_BASE_ANY,
    PER_BASE_NUMBER,
    RATIO_ASK,
    SEX_SPLIT,
)
from app.services.statistics import indicators, lookup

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
