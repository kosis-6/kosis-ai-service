"""질문 표현을 기준으로 지표 이름과 집계 대상을 보정한다."""

import re

from app.services.language import agegroup, timeref
from app.services.language.josa import josa
from app.services.qa import grounding, measures, parsing, patterns
from app.services.qa.patterns import (
    AGE_SEX,
    AGE_STEP,
    BABIES_BORN,
    BARE_FOREIGNER,
    BIRTH_WORDS,
    BIRTHS_PER_WOMAN,
    BY_AGE,
    BY_REGION,
    COMMON_WORD_REGIONS,
    DISTRIBUTION,
    DRAW_WORDS,
    INDICATOR_PATTERNS,
    MORE_SPECIFIC,
    NOT_BARE_FOREIGNER,
    OTHER_PEOPLE,
    OUT_OF_WEDLOCK,
    PCT_ASK,
    PEOPLE_COUNT,
    PEOPLE_SPLIT,
    PER_WOMAN_BIRTH,
    PYRAMID,
    PYRAMID_WORDS,
    REVERSE_BIRTH_SEX_RATIO,
    SEX_SPLIT,
    SEX_TOTAL,
    YEAR,
)
from app.services.statistics import indicators, lookup


def _generation_read_as_age(question, ages):
    """질문 이해가 'N세대'(세대구성)를 N세로 읽었는가: 연령이 모두 한 살이고 그 나이가 질문에
    'N세대'로만 나온다 ('1세대 가구' → 1세)"""
    if not ages:
        return False
    for band in ages:
        lo, hi = (list(band) + [None, None])[:2]
        if lo is None or lo != hi:
            return False
        if not re.search(rf"(?<!\d){lo}\s*세대", question):
            return False
        if re.search(rf"(?<!\d){lo}\s*(?:세(?!대)|살)", question):
            return False
    return True


def _age_axis(question, parsed, ages):
    """주민등록인구를 연령대로 나눈 질문이면 나누는 방식: 남녀도 함께면 AGE_SEX
    ('연령대별 남녀 인구' · '인구 피라미드'), 아니면 "age" ('연령별 인구 분포').
    지역별 목록이나 연도별 추이는 축이 하나 더 있어 해당하지 않는다"""
    people = indicators.canonical_name(parsed.get("indicator") or "") == "총인구"
    if ages or not people or not parsed.get("grounded"):
        return None
    if PYRAMID.search(question):
        return AGE_SEX
    if (
        BY_REGION.search(question)
        or len(parsed.get("regions") or []) > 1
        or parsed.get("type") == "trend"
    ):
        return None
    if not (BY_AGE.search(question) or AGE_STEP.search(question)):
        return None
    if SEX_SPLIT.search(question):
        return None if SEX_TOTAL.search(question) else AGE_SEX
    return "age"


def _asks_age_share(question, names, ages):
    """총인구 중 한 연령대의 비율을 묻는가 ('부산 청년 인구 비율'). 사전에 이름이 있는 비율
    (고령인구 비율)이나 다른 집단의 비율('30대 미혼 비율')은 아니다"""
    if not names <= {"총인구"} or len(ages or []) != 1 or not PCT_ASK.search(question):
        return False
    text = SHARE_WORDS.sub(" ", question)
    spans = [(a, b) for a, b, _ in agegroup.spans(text)]
    spans += [(a, b) for a, b, _ in parsing.age_spans(text)]
    for start, end in spans:
        text = text[:start] + " " * (end - start) + text[end:]
    return not OTHER_PEOPLE.search(text) and (not text.strip() or _only_plain_words(f"인구 {text}"))


RATE_NAME = re.compile(r"비율|비중|%|[률율](?![가-힣])|부양비|성비|지수|당")


def _keeps_rate_reading(question, reading, found):
    """비율 · 비중 · N명당을 물었고 질문 이해가 비율로 읽었으면, 질문 글자에 보이는 건수 지표로
    바꾸지 않는다 ('등록외국인 가운데 결혼이민자 비율' · '주민 1천 명당 등록외국인'을 등록외국인
    수로 바꾸면 건수로 답한다). 사전에 없는 이름은 이름이 비율을 말할 때만 둔다.
    두 지표 사이의 값(질문에 사전 지표가 둘 이상)이거나 기준 N명당일 때만 본다: 한 지표 안의
    구성('인구 중 남녀 비중')은 지금처럼 그 지표의 구성 · 비율 지표로 고친다"""
    if not reading or not patterns.asks_rate(question):
        return False
    target = indicators.spec(found)
    if target is None or lookup.kind_of(target) != "count":
        return False
    named = {name for *_, name in indicators.find_in_text(question)}
    if len(named) < 2 and not patterns.asks_per_base(question):
        return False
    own = indicators.spec(reading)
    if own is not None:
        return lookup.kind_of(own) != "count"
    return bool(RATE_NAME.search(str(reading)))


SEX_SAID = re.compile(r"남자|여자|남성|여성|남녀")


def _narrower_name(question, reading, found):
    """질문 이해가 읽은 이름이 글자로 찾은 지표보다 좁고 그 좁히는 말이 질문에 있나
    ('유소년 인구 부양비'에서 찾은 '부양비'는 총부양비지만 읽은 이름은 유소년부양비)"""
    reading = indicators._norm(reading or "")
    if found == "총인구" or not reading:
        return False
    said = indicators._norm(question)
    spec = indicators.spec(found) or {}
    for alias in sorted({found, *(spec.get("aliases") or [])}, key=len, reverse=True):
        name = indicators._norm(alias)
        if not reading.endswith(name) or name not in said:
            continue
        extra = reading[: -len(name)]
        if len(extra) < 2 or extra not in said or indicators.find_regions(extra):
            return False
        if re.search(r"\d", extra) or SEX_SAID.search(extra):
            return False
        # 수는 나이로 나눠 셀 수 있지만 비율 · 지수는 나이를 붙이면 다른 지표다
        return lookup.kind_of(spec) != "count" or not agegroup.spans(extra)
    return False


def _about_births(parsed):
    name = indicators.canonical_name(parsed.get("indicator") or "") or ""
    return "출생" in name or name == REVERSE_BIRTH_SEX_RATIO


PEOPLE_WORD = re.compile(r"사람|주민")


SHARE_WORDS = re.compile(
    r"(?:%|퍼센트|몇\s*프로|비율|비중)(?:이|은|는|을|를|으로|로|가|의)?"
    r"|차지하\S*|차지해\S*|어떻게\s*(?:돼요?|되나요|되지)|어때요?"
)


PEOPLE_YEAR = re.compile(YEAR.pattern + r"(?:에(?:는|도)?|당시)?")


PLAIN_PEOPLE_WORD = re.compile(
    r"^(?:사람들?|주민들?|총?인구수?|몇|몇명|"
    r"명(?:이야|이에요|입니까|인가요|인지|이나|이었어(?:요)?|이었나요|이었는지)?|수|얼마|얼마나|"
    r"총|전체|모두|다|더|제일|가장|어디|어느|쪽|중|누가|"
    r"순|순서|순위|위|등|상위|하위|곳|군데|개|구|시|군|도|동|읍|면|지역|도시|시도|시군구|전국|우리나라|"
    r"한|두|세|네|다섯|여섯|일곱|여덟|아홉|열|\d+|top\d*|"
    r"살아요?|사는|살던|살고|살지|사나요?|삽니까|살았어(?:요)?|살았나요|살았는지|"
    r"있었어(?:요)?|있었나요|있었는지|당시|많아요?|많은|많이|많나요?|많습니까|많을까|"
    r"적어요?|적은|적게|적나요?|있어요?|있나요?|있는|있습니까|돼요?|되나요?|되지|됩니까|되는지|"
    r"알려줘|알려|줘|보여줘|비교해줘|비교해|비교|차이|현재|지금|요즘|최근)$",
    re.IGNORECASE,
)


PEOPLE_PARTICLES = (
    "에서는", "에서", "에는", "으로", "보다", "까지", "부터", "이랑", "하고", "이나",
    "은", "는", "이", "가", "을", "를", "에", "의", "와", "과", "랑", "도", "로", "만", "나",
)  # fmt: skip


def _plain_token(token):
    cut = [token[: -len(p)] for p in PEOPLE_PARTICLES if token.endswith(p) and token != p]
    forms = [token, *cut]
    for form in forms:
        if PLAIN_PEOPLE_WORD.match(form) or indicators.find_regions(form) == [form]:
            return True
        if form not in COMMON_WORD_REGIONS and len(form) >= 2:
            if indicators.resolve_region(form).get("status") == "ok":
                return True
    return False


OTHER_PEOPLE_ASKED = "인구에 수식어"  # 전체 인구가 아닌 사람들을 물었다 ('장애인 인구')


def _hard_ungrounded(parsed, why):
    """사전 답을 검사 없이 표 경로로 넘긴다. 질문에 지표 이름이 없을 뿐인 경우("name")와 달리
    사전이 그 조건을 낼 수 없다는 뜻이 또렷한 이유다 (사전 지름길 D1이 건너뛰지 않음)"""
    parsed["grounded"] = False
    parsed["ungrounded_by"] = why


def _plain_people_question(question):
    if not PEOPLE_WORD.search(question) or OTHER_PEOPLE.search(question):
        return False
    return _only_plain_words(question)


def _only_plain_words(question):
    text = PEOPLE_YEAR.sub(" ", question)
    for ref in timeref.find(question):
        text = text.replace(ref["expr"], " ")
    tokens = re.findall(r"[가-힣A-Za-z0-9]+", text)
    return bool(tokens) and all(_plain_token(t) for t in tokens)


def correct_indicator(question, parsed, kind, ages, birth_ratio, undone_pct, today, fix):
    if kind not in ("other", "parse_error"):
        names = {name for *_, name in indicators.find_in_text(question)}
        if (
            "외국인주민 수" in names
            and parsing._only_basis_terms(question, "외국인주민 수")
            and parsing._past_foreign_residents(question, today)
        ):
            # 기준이 여럿인 '외국인 수 · 외국인 몇 명'도 단독 '외국인'과 같이 본다: 외국인주민
            # 통계에 없는 연도를 물으면 외국인주민 수로 정하지 않는다 (질문 이해의 읽기를 둔다)
            names.discard("외국인주민 수")
        if not names - {"총인구"}:
            names |= {
                name
                for pattern, name in INDICATOR_PATTERNS
                if pattern.search(question)
                and not (name == "총인구" and OTHER_PEOPLE.search(question))
            }
            if BABIES_BORN.search(question) or (
                PER_WOMAN_BIRTH.search(question) and BIRTHS_PER_WOMAN.search(question)
            ):
                per_woman = BIRTHS_PER_WOMAN.search(question)
                names |= {"합계출산율" if per_woman else "출생아 수"}
            if not names - {"총인구"} and (ages or parsed.get("age_group")):
                # 두 연령 구간의 비로 정해지는 지표
                # ('일하는 연령 100명이 부양하는 노인' = 노년부양비)
                names |= grounding.age_ratio_indicators(question)
            if not names - {"총인구"}:
                # 두 성별의 비로 정해지는 지표 ('여성 100명에 남성 몇 명꼴' = 성비)
                names |= grounding.sex_ratio_indicators(question)
            if not names - {"총인구"} and (ages or parsed.get("age_group")):
                if (
                    PEOPLE_COUNT.search(question)
                    and not patterns.asks_rate(question)
                    and not OTHER_PEOPLE.search(question)
                ):
                    names |= {"총인구"}
        if birth_ratio:
            names.add(birth_ratio)
        if OUT_OF_WEDLOCK.search(question) and BIRTH_WORDS.search(question):
            names |= {"혼인 외 출생아 비율" if PCT_ASK.search(question) else "혼인 외 출생아 수"}
        for specific, general in MORE_SPECIFIC.items():
            if specific in names:
                names -= general
        if (
            not names
            and BARE_FOREIGNER.search(question)
            and not NOT_BARE_FOREIGNER.search(question)
            and not parsing._past_foreign_residents(question, today)
        ):
            names = {"외국인주민 수"}
        # '10세 단위 인구'의 '10세 단위'는 나누는 폭이지 인구를 좁히는 말이 아니다
        population_question = AGE_STEP.sub(" ", parsing.without_survey(question))
        plain = _plain_people_question(population_question)
        if PYRAMID.search(question) and not OTHER_PEOPLE.search(question):
            # '인구 피라미드'는 지표 이름이 아니라 총인구를 보는 모양이다
            plain = True
            rest = PYRAMID_WORDS.sub(" ", population_question)
            if "인구" in rest:  # '남녀 인구를 인구 피라미드로': 앞의 '인구를'은 꾸미는 말이 아니다
                population_question = rest
            if indicators.canonical_name(parsed.get("indicator") or "") is None:
                fix("indicator", "총인구", "인구 피라미드 = 연령대별 남녀 인구")
                parsed.pop("unsupported", None)
        if names == {"총인구"} and indicators.spec(parsed.get("indicator")) is None:
            # 질문 이해가 '인구 분포' · '누적 막대그래프'를 지표로 적었다
            rest, axes = PEOPLE_SPLIT.subn(" ", DRAW_WORDS.sub(" ", population_question))
            if _only_plain_words(DISTRIBUTION.sub(" ", rest) if axes else rest):
                population_question = rest
                fix("indicator", "총인구", "인구를 나눠 보는 말")
                parsed.pop("unsupported", None)
        if not names and plain:
            names.add("총인구")
        if _asks_age_share(population_question, names, ages):
            names = {indicators.AGE_SHARE}
            if kind == "composition":
                kind = "value"
                fix("type", kind, "한 연령대의 비율")
        name = parsing._pick_indicator(question, names)
        if name is None and len(measures.asked_indicators(question)) <= 1:
            if population := indicators.population_spec(question):
                name = population["name"]
        current = indicators.canonical_name(parsed.get("indicator") or "")
        if name and current != name:
            said = (
                name == "총인구"
                and current is None
                and grounding._says_other_indicator(question, parsed)
            )
            if parsing._both_sides(current, name, question):
                names = names | {current}
            elif _keeps_rate_reading(question, parsed.get("indicator"), name):
                # 질문 이해의 비율 읽기를 둔다 (근거 여부는 아래에서 따로 본다).
                # 두 지표를 나눈 값이면 뒤의 _cross 가 그 계산으로 잇는다
                pass
            elif _narrower_name(question, parsed.get("indicator"), name):
                names = {current} if current else set()
                if not current:
                    parsed["unsupported"] = True  # 사전에 없는 더 좁은 지표: 통계표에서 찾는다
            elif parsing.same_family(current, name) and not parsing.splits_after(question, name):
                # 질문의 글자로 찾은 지표와 질문 이해가 고른 지표가 사전의 같은 묶음이다 ('혼자 사는
                # 집' = 1인 가구 수의 별칭, 질문 이해는 1인 가구 비율): 같은 대상의 수와 비율 가운데
                # 무엇을 물었는지는 글자가 아니라 뜻을 읽어야 안다. 글자로 찾은 쪽으로 덮어쓰지
                # 않는다 ('많아?' · '○○ 중 비율은?' · 이어 묻는 '그럼 비율은?'에 수만 답했다).
                # 지표 뒤 '중' 다음에 성별 · 연령이 오면 그 지표 안의 일부 비율이라 덮어쓴다
                names = names | {current}
            elif not said and (
                name != "총인구" or current is None or (ages and not PCT_ASK.search(question))
            ):
                fix("indicator", name, "질문의 지표 표현")
                parsed.pop("unsupported", None)
        if sibling := parsing._ratio_sibling(question, parsed, fix):
            names = names | {sibling}
        grounding._single_birth(question, parsed, fix)
        grounding._guard_indicator(question, parsed, names, fix)
        grounding._age_population(question, parsed, fix)
        current = indicators.canonical_name(parsed.get("indicator") or "")
        if current and (phrase := indicators.excluded_phrase(current, question)):
            fix(
                "indicator",
                parsed.get("term") or phrase,
                josa(f"'{current}'", "과와") + " 다른 통계",
            )
            parsed["unsupported"] = True
        kind = parsed.get("type")
        chosen = indicators.canonical_name(parsed.get("indicator") or "")
        parsed["grounded"] = (chosen in names) if chosen else None
        if parsed["grounded"] is False and grounding.defined_grounded(question, chosen):
            # 이름 대신 지표를 정하는 집단과 값의 꼴을 말했다
            # ('일하는 연령 100명이 부양하는 노인' · '여성 100명에 남성 몇 명꼴')
            parsed["grounded"] = True
        parsed.pop("ungrounded_by", None)
        if parsed["grounded"] is False:
            # 질문에 지표 이름 · 별칭이 글자로 없을 뿐이다. 이 경우만 사전 게이트가 조건을 검사해
            # 사전 답을 둘지 정한다 (사전 지름길 D1). 아래의 다른 이유는 검사 없이 넘긴다
            parsed["ungrounded_by"] = "name"
        both_sexes = grounding._both_sexes(question) and not OTHER_PEOPLE.search(question)
        if chosen == "총인구" and parsed["grounded"] is False and (plain or both_sexes):
            parsed["grounded"] = True
            parsed.pop("ungrounded_by", None)
        if chosen == "총인구":
            if measures.population_modifier(population_question):
                _hard_ungrounded(parsed, OTHER_PEOPLE_ASKED)
            elif kind in ("value", "trend", "compare", "composition"):
                measures._fix_short_population_region(population_question, parsed, fix)
        elif kind == "composition" and measures.population_modifier(parsed.get("indicator") or ""):
            # 사전에 없는 이름이라도 '장애인 인구 비율'은 전체 인구의 구성이 아니다
            _hard_ungrounded(parsed, OTHER_PEOPLE_ASKED)
            parsed["unsupported"] = True
        chosen_spec = indicators.spec(chosen) if chosen else None
        if undone_pct and chosen_spec and lookup.kind_of(chosen_spec) == "count":
            _hard_ungrounded(parsed, "비율을 물었는데 건수 지표")
    return kind
