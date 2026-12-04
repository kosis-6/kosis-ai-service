"""인구 수식어와 여러 지표를 함께 물은 질문 나누기."""

import re
import unicodedata

from app.core.stats_db import StatsTableMissing
from app.services.calculation import computing
from app.services.language import agegroup, monthref, timeref
from app.services.qa import grounding, parsing, patterns
from app.services.qa.patterns import (
    AND_WORDS,
    BY_AGE,
    BY_REGION,
    CHANGE_ASK,
    COMMON_WORD_REGIONS,
    FUTURE_WORDS,
    HALF,
    LATEST,
    MAX_INDICATORS,
    MONTH_ONE,
    MONTH_SPAN,
    NATIONWIDE,
    PLAIN_POPULATION,
    POPULATION_NOUN,
    POPULATION_PARTICLE,
    QUARTER,
    SEX_SPLIT,
    SPAN,
    UNSUPPORTED_MEASURE,
    YEAR,
)
from app.services.statistics import indicators
from app.services.table_binding import band as unit_band


def unsplit_condition(question):
    """사전 지표가 나눠 두지 않은 조건을 질문에서 찾는다.

    체중, 임신 주수, 혼인 기간과 '5년 미만' 같은 구간이 해당하며, 그 조건으로 나뉜 통계표를 찾게
    한다. 기간을 말한 '년' 구간('2015~2024년')은 뺀다.
    """
    if words := unit_band.asked_words([question]):
        return words[0].word
    if m := UNSUPPORTED_MEASURE.search(question):
        return m[0].strip()
    for b, shown in unit_band.parse_ask(question):
        if not _period_band(question, b, shown):
            return shown
    return None


def _period_band(question, band, shown):
    """'년' 구간이 조건이 아니라 기간인지 본다.

    그 길이를 가진 대상을 바로 앞에 말했으면 조건이다('혼인 지속기간 5년 미만', '동거기간 20~24년').
    두 해 사이('23~24년'), 때를 말하는 말 뒤('최근 5년 넘게'), 변화를 묻는 말 앞('5년 넘게 인구가
    줄어든')은 기간이다. 연도('2015~2024년')는 언제나 기간이다.
    """
    if band.unit != "년":
        return False
    if any(v is not None and v >= 1900 for v in (band.lo, band.hi)):
        return True
    text = unicodedata.normalize("NFKC", question)
    at = text.find(shown)
    if at < 0:
        return False
    before = text[:at].split()
    word = POPULATION_PARTICLE.sub("", before[-1]) if before else ""
    timed = bool(word) and (bool(LATEST.fullmatch(word)) or _time_word(word))
    if word and not timed and not indicators.find_regions(word):
        return False
    if timed or (band.lo is not None and band.hi is not None):
        return True
    return bool(CHANGE_ASK.search(text[at + len(shown) :]))


def population_modifier(question):
    if group := agegroup.resolve(question):
        question = re.sub(rf"{re.escape(group.expr)}층?", " ", question)
    if group := grounding.region_group(question):
        question = question.replace(group[0], " ")
    if sub := patterns.find_sub_area(question):
        question = question.replace(sub[0], " ")
    question = BY_AGE.sub(" ", question)
    for m in POPULATION_NOUN.finditer(question):
        if BY_REGION.fullmatch(m[1]):
            continue
        if any(SEX_SPLIT.fullmatch(w) for w in (m[1], POPULATION_PARTICLE.sub("", m[1]))):
            before = question[: m.start(1)].split()
            if before and not re.search(r"(와|과|하고|랑|및|,)$", before[-1]):
                if word := _modifier_word(before[-1]):
                    return word
            continue
        start = m.start(1)
        while start and question[start - 1].isdigit():
            start -= 1
        token = question[start : m.end(1)]
        if word := _numeric_modifier(token) if start < m.start(1) else _modifier_word(token):
            return word
        if (before := _word_before_numeric_age(question[: m.start(1)], m[1])) and (
            word := _modifier_word(before)
        ):
            return word
    return None


def _modifier_word(token):
    """'인구'를 꾸미는 말이면 그 말 (조사를 뗀 짧은 쪽), 지역 · 연령 · 때 · 흔한 말이면 None."""
    words = {token, POPULATION_PARTICLE.sub("", token) or token}
    if any(w in PLAIN_POPULATION or re.search(r"\d", w) or _time_word(w) for w in words):
        return None
    if any(
        indicators.find_regions(w) or agegroup.resolve(w) or _resolve_short_region(w) for w in words
    ):
        return None
    return min(words, key=len)


NUMERIC_UNIT = re.compile(
    r"(?:\d+\s*(?:년|월|일|분기|세(?!대)|살|만|천|백|억|명|개|곳|위)|\d*0\s*대)"
)


def _numeric_modifier(token):
    """숫자로 시작하는 '인구' 앞 말이 꾸미는 말이면 그 말 ('3인가구' · '2세대가구' · '2자녀가구').

    숫자에 붙은 단위일 뿐이면 None ('2025년' · '30대').
    """
    word = POPULATION_PARTICLE.sub("", token) or token
    if NUMERIC_UNIT.match(word) or _time_word(word):
        return None
    return word


NUMERIC_AGE_TAIL = {"이상", "이하", "미만", "초과", "세", "살", "대", "만", "~", "-"}
TIME_ANCHOR = {"기준", "당시", "때"}


def _time_word(word):
    """'요즘', '내년'처럼 때를 말하는 낱말인지 본다.

    질문의 때를 읽는 규칙이 통째로 알아보는 말은 인구를 꾸미는 말이 아니다.
    """
    if word in TIME_ANCHOR or LATEST.fullmatch(word) or FUTURE_WORDS.fullmatch(word):
        return True
    ref = timeref.resolve(word)
    return bool(ref and ref.expr == word)


def _word_before_numeric_age(text, tail):
    """'…가구의 85세 이상' + '인구' 바로 앞 말(tail)에서 '가구의'.

    건너뛴 말이 숫자 연령 (agegroup.NUMERIC_AGE: 85세 · 30대 · 65살)이 아니거나('3개'), 그 앞이
    비었거나 '와 · 랑'처럼 다른 대상을 잇는 말이면 None.
    """
    tokens = text.split()
    skipped = []
    while tokens and (re.search(r"\d", tokens[-1]) or tokens[-1] in NUMERIC_AGE_TAIL):
        skipped.insert(0, tokens.pop())
    numeric = bool(agegroup.NUMERIC_AGE.search(" ".join(skipped) + tail))
    while tokens and _time_word(POPULATION_PARTICLE.sub("", tokens[-1]) or tokens[-1]):
        tokens.pop()
    if not numeric or not tokens or re.search(r"(와|과|하고|랑|및|,)$", tokens[-1]):
        return None
    return tokens[-1]


def _resolve_short_region(word):
    if len(word) < 2 or word in COMMON_WORD_REGIONS:
        return None
    try:
        region = indicators.resolve_region(word)
    except StatsTableMissing:
        return None
    return region if region["status"] in ("ok", "ambiguous_region") else None


def _fix_short_population_region(question, parsed, fix):
    matches = list(POPULATION_NOUN.finditer(question))
    if len(matches) != 1 or len(parsed.get("regions") or []) > 1:
        return
    match = matches[0]
    prefix = question[: match.start(1)].split()
    explicit = indicators.find_regions(question)
    if explicit and (len(explicit) != 1 or not prefix or explicit[0] != prefix[-1]):
        return
    for word in dict.fromkeys((match[1], POPULATION_PARTICLE.sub("", match[1]))):
        if word in PLAIN_POPULATION or indicators.find_regions(word):
            continue
        if not (region := _resolve_short_region(word)):
            continue
        if explicit:
            region = indicators.resolve_region(f"{explicit[0]} {word}")
            if region["status"] != "ok" or region["kind"] not in ("시군구", "일반구"):
                continue
        name = region["display"] if region["status"] == "ok" else word
        if parsed.get("regions") != [name]:
            fix("regions", [name], "질문의 짧은 지역 이름")
        return


MEASURE_JOIN = re.compile(
    r"(?<=[가-힣0-9])(?:이랑|랑|하고|와|과)\s+|\s*(?:(?<!\d),|,(?!\d))\s*|\s+(?:및|그리고)\s+"
)
MEASURE_TAIL = re.compile(r"(?:수|율|비율|비중|인구|가구|건수|세대)$")
ASK_TAIL = re.compile(r"\s+(?:알려|보여|얼마|몇|각각|비교|궁금|어때|좀|같이|함께).*$")
MEASURE_LIST = re.compile(r"각각|둘\s*다|두\s*지표")
MEASURE_RELATION = re.compile(r"비교|차이|대비|몇\s*배|나누|합쳐|더해|합산")


def _measure_text(part):
    return re.sub(r"(?:은|는|이|가|을|를|도)$", "", ASK_TAIL.sub("", part).strip(" ?.!"))


def _measure_phrase(part):
    text = _measure_text(part)
    return _measure_text(
        " ".join(
            w
            for w in text.split()
            if not YEAR.search(w)
            and not indicators.find_regions(w)
            and w not in {"기준", "기준으로"}
        )
    )


GROUP_SCOPE = re.compile(
    r"^(?:시도|시·도|시군구|시·군·구|광역시도|지역|시|도|구|군|읍면동)(?:별|마다)(?:로|의|로는)?$"
)


def _group_words(text):
    return [w for w in text.split() if GROUP_SCOPE.match(w)]


def _share_measure_scope(part, sibling):
    shared = []
    if not patterns._says_year(part):
        date_range = monthref.DATED_RANGE.search(sibling)
        if explicit := date_range or SPAN.search(sibling) or YEAR.search(sibling):
            shared.append(explicit[0])
        elif len(refs := timeref.find(sibling)) == 1:
            shared.append(refs[0]["expr"])
    if not (NATIONWIDE.search(part) or indicators.find_regions(part)):
        if NATIONWIDE.search(sibling):
            shared.append("전국")
        elif len(places := indicators.find_regions(sibling)) == 1:
            shared.append(places[0])
    if not _group_words(part):
        shared += _group_words(sibling)[:1]
    return " ".join([*shared, part, "알려줘"])


def separate_measures(question):
    parts = [p.strip() for p in MEASURE_JOIN.split(question.strip()) if p.strip()]
    if len(parts) != 2 or MEASURE_RELATION.search(question):
        return None
    scoped_age = any(_says_age(p) for p in parts)
    if not scoped_age and (not MEASURE_LIST.search(question) or asked_indicators(question)):
        return None
    names = [_measure_phrase(part) for part in parts]
    if names[0] == names[1] or not all(
        name and (MEASURE_TAIL.search(name) or indicators.find_in_text(name)) for name in names
    ):
        return None

    first, second = map(_measure_text, parts)
    questions = (_share_measure_scope(first, second), _share_measure_scope(second, first))
    return list(zip(names, questions, strict=True))


def scope_pairs(question):
    """묶음마다 연도와 지역이 함께 다른 질문을 묶음으로 나눈다.

    '2020년 서울 인구와 2025년 부산 인구'는 지역 목록 하나와 기간 하나로 담을 수 없다. 같은 해 두
    지역이나 같은 지역 두 해는 조건 하나로 담는다.

    Returns:
        [지역, 연도] 목록. 나눌 필요가 없거나 묶음마다 지표가 다르면 None.
    """
    parts = [p.strip() for p in MEASURE_JOIN.split(question.strip()) if p.strip()]
    if len(parts) < 2:
        return None
    pairs = []
    for part in parts:
        years = set(YEAR.findall(part))
        places = [r for r in indicators.find_regions(part) if r != "전국"]
        if len(years) != 1 or len(places) != 1:
            return None
        pair = [places[0], int(next(iter(years)))]
        if len(months := computing.months_asked(part)) == 1:
            pair.append(months[0])
        pairs.append(pair)
    if len({pair_period(p) for p in pairs}) < 2 or len({p[0] for p in pairs}) < 2:
        return None
    relation = re.compile(rf"(?:{MEASURE_RELATION.pattern})\S*")
    measures = {m for p in parts if (m := _measure_phrase(relation.sub(" ", _without_months(p))))}
    return pairs if len(measures) <= 1 else None


def pair_period(pair):
    return pair[1], tuple(pair[2]) if len(pair) > 2 else ()


def _without_months(text):
    """묶음 구절의 달 말('3월' · '1~3월' · '상반기')을 뺀 것: 묶음마다 다른 달은 측정이 아니다."""
    text = MONTH_SPAN.sub(" ", text)
    for word in HALF:
        text = text.replace(word, " ")
    return MONTH_ONE.sub(" ", QUARTER.sub(" ", text))


def _scope_pairs(question, parsed, fix):
    if (
        parsed.get("type") not in ("value", "compare", "trend")
        or len(parsed.get("indicators") or []) > 1
        or parsed.get("cross")
        or parsed.get("group")
        or not (pairs := scope_pairs(question))
    ):
        return
    parsed["pairs"] = pairs
    if any(len(p) > 2 for p in pairs):
        parsed["months"] = parsed["months_each"] = None
    fix("regions", [p[0] for p in pairs], "묶음마다 지역")
    fix("year", max(p[1] for p in pairs), "묶음마다 연도")
    parsed["start_year"] = parsed["end_year"] = None
    if parsed.get("type") != "value":
        fix("type", "value", "묶음마다 값")
    parsed.setdefault("asked", {})["latest"] = False


def unlisted_measure(question):
    parts = [p for p in MEASURE_JOIN.split(question.strip()) if p and p.strip()]
    if len(parts) < 2:
        return None
    listed = [bool(indicators.find_in_text(p)) for p in parts]
    if not any(listed):
        return None
    for part, has in zip(parts, listed, strict=True):
        if has:
            continue
        phrase = _measure_phrase(part)
        if len(indicators._norm(phrase)) >= 2 and MEASURE_TAIL.search(indicators._norm(phrase)):
            return phrase
    return None


def _says_age(text):
    return bool(parsing.extract_ages(text) or agegroup.resolve(text))


SHARED_WHEN = re.compile(r"^(?:(?:19|20)\d{2}년?|작년|올해|지난해|재작년|최근)")


EITHER_OR = re.compile(
    r"(?:(?<=많아)|(?<=높아)|(?<=낮아)|(?<=적어)|(?<=커)|(?<=작아)|(?<=많니)|(?<=높니))\??\s+"
)


def measure_question(question, measure):
    parts = [
        q.strip()
        for p in MEASURE_JOIN.split(question.strip())
        if p and p.strip()
        for q in EITHER_OR.split(p)
        if q.strip()
    ]
    key = indicators._norm(measure)
    own = next((p for p in parts if key in indicators._norm(p)), measure)
    grouped = bool(_group_words(own))
    shared = [
        w
        for p in parts
        if p != own and indicators.find_in_text(p)
        for w in p.split()
        if SHARED_WHEN.match(w)
        or indicators.find_regions(w)
        or _resolve_short_region(w)
        or (not grouped and GROUP_SCOPE.match(w))
    ]
    return " ".join([*shared, own])


def asked_indicators(question):
    spans = sorted(indicators.find_in_text(question))
    text = indicators._norm(question)
    names = [spans[0][2]] if spans else []
    for (_, end, _), (start, _, name) in zip(spans, spans[1:], strict=False):
        if not AND_WORDS.match(text[end:start]):
            return []
        names.append(name)
    names = list(dict.fromkeys(names))
    return names[:MAX_INDICATORS] if len(names) > 1 else []
