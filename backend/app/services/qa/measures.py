"""인구 수식어와 여러 지표를 함께 물은 질문 나누기."""

import re

from app.core.stats_db import StatsTableMissing
from app.services import (
    agegroup,
    indicators,
    monthref,
    timeref,
)
from app.services.qa import computing, grounding, parsing, patterns
from app.services.qa.patterns import (
    AND_WORDS,
    BY_REGION,
    COMMON_WORD_REGIONS,
    FUTURE_WORDS,
    LATEST,
    MAX_INDICATORS,
    NATIONWIDE,
    NUMERIC_UNIT,
    PLAIN_POPULATION,
    POPULATION_NOUN,
    POPULATION_PARTICLE,
    SEX_SPLIT,
    SPAN,
    YEAR,
    find_sub_area,
)


def population_modifier(question):
    if group := agegroup.resolve(question):
        question = question.replace(group.expr, " ")
    if group := grounding.region_group(question):
        question = question.replace(group[0], " ")
    if sub := find_sub_area(question):
        question = question.replace(sub[0], " ")
    for m in POPULATION_NOUN.finditer(question):
        if BY_REGION.fullmatch(m[1]):
            continue
        if any(SEX_SPLIT.fullmatch(w) for w in (m[1], POPULATION_PARTICLE.sub("", m[1]))):
            # '성별 · 남녀 인구'는 남녀로 나눈 인구 (_both_sexes와 같은 기준)이지 인구를 좁히는
            # 말이 아니다. 그 앞의 말은 같은 기준으로 본다 ('외국인 성별 인구'의 '외국인')
            before = question[: m.start(1)].split()
            if before and not re.search(r"(와|과|하고|랑|및|,)$", before[-1]):
                if word := _modifier_word(before[-1]):
                    return word
            continue
        start = m.start(1)
        while start and question[start - 1].isdigit():
            start -= 1
        # 숫자까지 한 낱말로 본다: '2025년 인구'의 '년'은 숫자에 붙은 때 단위라 꾸미는 말이 아니고,
        # '3인가구 인구'의 '3인가구'는 가구를 꾸미는 말이다
        token = question[start : m.end(1)]
        if word := _numeric_modifier(token) if start < m.start(1) else _modifier_word(token):
            return word
        # '가구의 85세 이상 인구' · '외국인 30대 인구': 숫자 연령은 이름 연령(노인 · 청년)과 달리
        # 위에서 지우지 않아 '인구' 바로 앞이 '이상' · '세'가 된다. 그 숫자 연령을 건너뛰고 앞의
        # 말을 같은 기준으로 본다 (세대구성 같은 조건을 버리지 않게)
        if (before := _word_before_numeric_age(question[: m.start(1)], m[1])) and (
            word := _modifier_word(before)
        ):
            return word
    return None


def _modifier_word(token):
    """'인구'를 꾸미는 말이면 그 말 (조사를 뗀 짧은 쪽), 지역 · 연령 · 때 · 흔한 말이면 None"""
    words = {token, POPULATION_PARTICLE.sub("", token) or token}
    if any(w in PLAIN_POPULATION or re.search(r"\d", w) or _time_word(w) for w in words):
        return None
    if any(
        indicators.find_regions(w) or agegroup.resolve(w) or _resolve_short_region(w) for w in words
    ):
        return None
    return min(words, key=len)


def _numeric_modifier(token):
    """숫자로 시작하는 '인구' 앞 말이 꾸미는 말이면 그 말 ('3인가구' · '2세대가구' · '2자녀가구').
    숫자에 붙은 단위일 뿐이면 None ('2025년' · '30대')"""
    word = POPULATION_PARTICLE.sub("", token) or token
    if NUMERIC_UNIT.match(word) or _time_word(word):
        return None
    return word


NUMERIC_AGE_TAIL = {"이상", "이하", "미만", "초과", "세", "살", "대", "만", "~", "-"}
TIME_ANCHOR = {"기준", "당시", "때"}  # '작년 기준' · '그 당시': 앞의 때를 붙잡는 말


def _time_word(word):
    """때를 말하는 낱말: 질문의 때를 읽는 규칙(timeref · LATEST · FUTURE_WORDS)이 통째로
    알아보는 말. '요즘 인구' · '내년 인구'의 '요즘' · '내년'은 인구를 꾸미지 않는다"""
    if word in TIME_ANCHOR or LATEST.fullmatch(word) or FUTURE_WORDS.fullmatch(word):
        return True
    ref = timeref.resolve(word)
    return bool(ref and ref.expr == word)


def _word_before_numeric_age(text, tail):
    """'…가구의 85세 이상' + '인구' 바로 앞 말(tail)에서 '가구의'. 건너뛴 말이 숫자 연령
    (agegroup.NUMERIC_AGE: 85세 · 30대 · 65살)이 아니거나('3개'), 그 앞이 비었거나
    '와 · 랑'처럼 다른 대상을 잇는 말이면 None"""
    tokens = text.split()
    skipped = []
    while tokens and (re.search(r"\d", tokens[-1]) or tokens[-1] in NUMERIC_AGE_TAIL):
        skipped.insert(0, tokens.pop())
    numeric = bool(agegroup.NUMERIC_AGE.search(" ".join(skipped) + tail))
    # '1인 가구의 작년 기준 85세 이상': 숫자 연령과 꾸미는 말 사이의 때 말도 건너뛴다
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
    """묶음마다 연도와 지역이 함께 다른 질문 → [[지역, 연도], ...] ('2020년 서울 인구와 2025년 부산
    인구'). 지역 목록 하나와 기간 하나로는 담을 수 없어 묶음마다 계산한다. 같은 해 두 지역 · 같은
    지역 두 해는 조건 하나로 담고, 묶음마다 다른 지표를 말하면 지표 나누기가 맡는다 (None)"""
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
            pair.append(months[0])  # 묶음마다 달 ('2020년 3월 서울 … 2025년 5월 부산')
        pairs.append(pair)
    if len({pair_period(p) for p in pairs}) < 2 or len({p[0] for p in pairs}) < 2:
        return None
    relation = re.compile(rf"(?:{MEASURE_RELATION.pattern})\S*")  # '비교해줘' · '차이는?'
    measures = {m for p in parts if (m := _measure_phrase(relation.sub(" ", _without_months(p))))}
    return pairs if len(measures) <= 1 else None


def pair_period(pair):
    return pair[1], tuple(pair[2]) if len(pair) > 2 else ()


def _without_months(text):
    """묶음 구절의 달 말('3월' · '1~3월' · '상반기')을 뺀 것: 묶음마다 다른 달은 측정이 아니다"""
    text = computing.MONTH_SPAN.sub(" ", text)
    for word in computing.HALF:
        text = text.replace(word, " ")
    return computing.MONTH_ONE.sub(" ", computing.QUARTER.sub(" ", text))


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
        parsed["months"] = parsed["months_each"] = None  # 달은 묶음마다 (_pair_question)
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


def measure_question(question, measure):
    parts = [p.strip() for p in MEASURE_JOIN.split(question.strip()) if p and p.strip()]
    key = indicators._norm(measure)
    own = next((p for p in parts if key in indicators._norm(p)), measure)
    shared = [
        w
        for p in parts
        if p != own and indicators.find_in_text(p)
        for w in p.split()
        if SHARED_WHEN.match(w) or indicators.find_regions(w) or _resolve_short_region(w)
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
