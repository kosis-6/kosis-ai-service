"""LLM이 읽은 조건을 질문 문장에 맞춰 바로잡는 단계(correct)."""

import re
from datetime import date

from app.services.calculation import cross_indicator
from app.services.language import agegroup, monthref, timeref
from app.services.language.josa import josa
from app.services.qa import computing, grounding, measures, parsing, patterns, reading, region_share
from app.services.qa.patterns import (
    AGE_SEX,
    AGE_STEP,
    AXIS_REGION,
    BABIES_BORN,
    BARE_FOREIGNER,
    BIRTH_CLEAR,
    BIRTH_GENDER_WORDS,
    BIRTH_HOW_MANY,
    BIRTH_PER_WOMAN,
    BIRTH_RATIO_OPPOSITE,
    BIRTH_SEX_RATIO,
    BIRTH_SEX_RATIO_WORDS,
    BIRTH_TOPIC,
    BIRTH_WORDS,
    BIRTHS_PER_WOMAN,
    BY_AGE,
    BY_REGION,
    CAUSAL,
    CHANGE_ASK,
    CHANGE_RANK,
    COMMON_WORD_REGIONS,
    COMPOSITION_WORDS,
    DECREASE_WORDS,
    DISTRIBUTION,
    DRAW_WORDS,
    GENDER_WORDS,
    HOUSEHOLD_MEMBER_GENDER,
    INDICATOR_PATTERNS,
    MORE_SPECIFIC,
    MOVE_OTHER_TOPIC,
    MOVE_REASON,
    MOVE_REASON_SCOPE,
    MOVE_TO,
    MOVE_WORD,
    NATIONAL_NAMES,
    NATIONWIDE,
    NO_REGION_TYPES,
    NOT_BARE_FOREIGNER,
    OTHER_AXIS,
    OTHER_PEOPLE,
    OUT_OF_WEDLOCK,
    PCT_ASK,
    PEOPLE_COUNT,
    PEOPLE_SPLIT,
    PER_WOMAN_BIRTH,
    PYRAMID,
    PYRAMID_WORDS,
    RANK_ASK,
    REVERSE_BIRTH_SEX_RATIO,
    SEX_IMPLIED,
    SEX_SPLIT,
    SEX_TOTAL,
    SEX_WORD,
    SINCE,
    SPAN,
    STATS_WORDS,
    UNIT_SUFFIX,
    WHY_WORDS,
    YEAR,
    YEAR_ASKED,
)
from app.services.retrieval import slots
from app.services.review import substitute
from app.services.statistics import indicators, lookup

SPAN_KINDS = ("recent", "span", "span_from", "span_until", "until_now", "vs_now")
RANGE_YEARS = re.compile(r"(?:19|20)\d{2}\s*년?\s*[~∼–-]\s*(?:19|20)\d{2}\s*년")


def _over_period(question: str, parsed: dict) -> bool:
    start, end = parsed.get("start_year"), parsed.get("end_year")
    refs = parsed.get("time_refs") or []
    if not start:
        return False
    if any(ref.get("kind") in SPAN_KINDS for ref in refs):
        return True
    if SINCE.search(question):
        return end is None or end > start
    return bool(end and end > start and RANGE_YEARS.search(question))


def _code_of(name):
    try:
        place = indicators.resolve_region(name)
    except Exception:
        return None
    return place if place.get("status") == "ok" else None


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


def _last_of_years(question, parsed, fix):
    """연령대별 인구는 한 해씩 보인다: 여러 해를 말했으면 마지막 해로 답하고 그 사실을 밝힌다"""
    years = sorted({int(y) for y in YEAR.findall(question)})
    if len(years) > 1:
        fix("year", years[-1], "연령대별 인구는 한 해씩")
        parsed["years_said"] = years


def _placed_sub_area(question, area, mapped):
    """생활권 이름(SUB_AREAS) → [이름, 속한 시군구, 같은 이름 동이 있는 다른 곳들].
    같은 이름의 동이 다른 곳에도 있다 ('중동' = 부천 · 부산 해운대구 · 대구 수성구).
      질문이 다른 지역을 말함   그 지역 안의 동으로 (시군구면 그곳, 시도면 그 시도 안 같은 이름 동의
                               시군구가 하나일 때 그곳, 아니면 속한 곳 없음)
      지역 없이 이름만         고정한 곳 + 같은 이름 동이 있는 다른 곳 (답에 밝힌다)"""
    try:
        places = substitute.same_name_places(area, computing._dong_labels())
    except Exception:
        places = []
    first = _code_of(mapped.split(",")[0].strip())
    home = str((first or {}).get("region_code") or "")[:4]

    def holds(place):  # 말한 지역이 고정한 곳을 품는가 ('경기 중동', '부천 중동')
        code = str(place.get("region_code") or "")
        n = min(len(code), len(home))
        return bool(home) and code[:n] == home[:n]

    def local(label):  # '경상북도 포항시 남구' → {'포항'} (시도 말 · 한 글자는 뺀다)
        words = re.split(r"[\s,·]+", label)[1:] if " " in label else [label]
        stems = {re.sub(r"(특별자치시|광역시|특별시|시|군|구)$", "", w) for w in words}
        return {w for w in stems if len(w) >= 2}

    if any(w in question for w in local(mapped)):
        return [area, mapped, []]  # 고정한 곳을 말했다 ('부천 중동')
    hits = [
        label
        for code, label in places
        if not code.startswith(home) and any(w in question for w in local(label))
    ]
    if len(hits) == 1:
        return [area, hits[0], []]  # 같은 이름 동이 있는 다른 곳을 말했다 ('포항 송도동')
    said = [p for n in indicators.find_regions(question) if n != "전국" and (p := _code_of(n))]
    if said and not any(holds(p) for p in said):
        place = said[-1]
        if place.get("kind") != "시도":
            return [area, place.get("display"), []]
        sido = str(place.get("region_code") or "")[:2]
        inside = [label for code, label in places if code.startswith(sido)]
        return [area, inside[0] if len(inside) == 1 else None, []]
    if said:
        return [area, mapped, []]  # 고정한 곳을 품는 지역을 말했다 ('경기 광교')
    others = [label for code, label in places if home and not code.startswith(home)]
    return [area, mapped, others]


def correct(question, parsed, today=None):
    question = parsing._localized_question(question)
    if population := indicators.population_spec(question):
        parsed["population_survey"] = population["population_survey"]
    birth_ratio, birth_ratio_base = parsing.birth_sex_ratio_reference(question) or (None, None)
    if birth_ratio is None and BIRTH_SEX_RATIO_WORDS.search(question):
        birth_ratio = BIRTH_SEX_RATIO
    parsed.pop("birth_ratio_base", None)
    today = today or date.today()
    kind = parsed.get("type")
    fixes = []

    def fix(key, value, reason):
        fixes.append(f"{key}: {parsed.get(key)!r} → {value!r} ({reason})")
        parsed[key] = value

    parsing._blank_to_none(parsed, fix)
    name = parsed.get("indicator")
    if name and indicators.spec(name) is None:
        bare = UNIT_SUFFIX.sub("", name)
        if bare != name and indicators.spec(bare) is not None:
            fix("indicator", bare, "지표 이름 뒤의 단위 표기")

    undone_pct = False
    if kind == "causal" and not (CAUSAL.search(question) or WHY_WORDS.search(question)):
        kind = "value"
        fix("type", kind, "원인을 묻는 말이 없음")
        undone_pct = bool(PCT_ASK.search(question))
    if kind == "other" and CAUSAL.search(question):
        fix("type", "causal", "원인·효과를 묻는 질문")
        kind = "causal"
    elif kind == "other" and (STATS_WORDS.search(question) or indicators.find_in_text(question)):
        kind = "compare" if len(parsed.get("regions") or []) > 1 else "value"
        if COMPOSITION_WORDS.search(question) and re.search(rf"남녀|{SEX_WORD}|연령", question):
            kind = "composition"
        elif kind == "value" and CHANGE_ASK.search(question):
            # 질문 이해가 유형을 못 정한 통계 질문을 살릴 때 늘 값 하나로 살렸다. 변화를 물은
            # 말('얼마나 줄었어')이면 추이다: 기간은 아래 규칙이 최근 6개 연도로 채운다
            kind = "trend"
        fix("type", kind, "통계를 묻는 질문")
        if indicators.spec(parsed.get("indicator")) is None and STATS_WORDS.search(question):
            parsed["unsupported"] = True

    ages = parsing.extract_ages(question)
    if ages:
        parsed["ages"] = ages
        if note := computing.decade_part_note(question):
            parsed["age_note"] = note
    elif (group := agegroup.resolve(question)) and not (
        group.lo == 0 and (birth_ratio or _about_births(parsed))
    ):
        parsed["age_group"] = {"expr": group.expr, "range": group.label(), "basis": group.basis}
        ages = [[group.lo, group.hi]]
        parsed["ages"] = ages
    elif (born := slots.birth_spans(question)) and not _about_births(parsed):
        # 출생을 세는 지표('○○년생이 몇 명 태어났나')는 출생 연도가 곧 조회 연도다:
        # 나이로 돌리지 않는다
        said = [int(y) for y in YEAR.findall(question)]
        parsed["born"] = {"expr": slots.birth_expr(question), "spans": [list(b) for b in born]}
        bands = slots.birth_ages(born, max(said) if said else today.year - 1)
        ages = [list(b) for b in bands] or None
        parsed["ages"] = ages
    elif _generation_read_as_age(question, parsed.get("ages")):
        fix("ages", None, "'N세대'는 연령이 아니라 세대구성")
    if parsed.get("sex") not in (None, "", "계", "남", "여"):
        fix("sex", "계", "성별 값 정리")
    if parsed.get("level") in ("구", "시군구별", "구별", "군", "시군"):
        fix("level", "시군구", "지역 수준 정리")
    if sub := patterns.find_sub_area(question):
        parsed["sub_area"] = _placed_sub_area(question, *sub)
    merged = grounding._merge_regions(parsed.get("regions") or [], question)
    if merged != (parsed.get("regions") or []):
        fix("regions", merged, "시도와 시군구를 한 지역으로")
    regions = [r for r in parsed.get("regions") or [] if r not in NATIONAL_NAMES]
    if not regions and kind not in ("other", "parse_error") and not NATIONWIDE.search(question):
        found = [r for r in indicators.find_regions(question) if r != "전국"]
        if found:
            fix("regions", found, "질문의 지역 이름")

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

    sp = indicators.spec(parsed.get("indicator"))
    is_comp = sp is not None and lookup.kind_of(sp) == "composition"
    group_compare = False
    not_composition = False
    age_axis = _age_axis(question, parsed, ages)
    if age_axis == "age":
        if kind != "composition":
            fix("type", "composition", "연령대별 인구")
            kind = "composition"
        if parsed.get("by") not in (None, "age"):
            fix("by", "age", "연령대별 인구")
        step = AGE_STEP.search(question)
        if step or not COMPOSITION_WORDS.search(question):
            # 구성비를 묻지 않으면 세 연령층의 비중이 아니라 연령대마다의 사람 수로 답한다
            parsed["age_step"] = int(step[1]) if step else 5
            _last_of_years(question, parsed, fix)
        if not parsed.get("regions"):
            fix("regions", ["전국"], "지역을 말하지 않음")
    elif age_axis == AGE_SEX:
        if kind != "composition":
            fix("type", "composition", "연령대별 남녀 인구")
            kind = "composition"
        fix("by", AGE_SEX, "연령대별 남녀 인구")
        if step := AGE_STEP.search(question):
            parsed["age_step"] = int(step[1])
        if not parsed.get("regions"):
            fix("regions", ["전국"], "지역을 말하지 않음")
        _last_of_years(question, parsed, fix)
    elif is_comp and kind not in ("composition", "causal"):
        fix("type", "composition", "구성비 지표")
    elif kind == "composition" and not is_comp:
        population = sp is None or sp["name"] == "총인구"
        if not population and patterns.SHARE_BY.search(question):
            _hard_ungrounded(parsed, "지표를 한 분류로 나눈 구성비")
        elif not (population and COMPOSITION_WORDS.search(question) and not ages):
            kind = "rank" if BY_REGION.search(question) else "value"
            fix("type", kind, "구성·비중을 묻지 않음")
            not_composition = True
    # 묶음 규칙은 유형을 고친 뒤에 본다: 질문 이해가 구성비로 읽은 '영남권 시도별 인구'도 묶음이다
    if (
        kind in ("value", "rank", "compare")
        and not is_comp
        and grounding._by_group_members(question)
    ):
        # '영남권 시도별 … 비교' · '수도권 지역별' · '광역시별': 묶음 지역끼리 비교.
        # 지역별 목록(_read_region_list)으로 가면 전국 순위가 되거나('시별' → 첫 시도의 구 순위)
        # 묶음이 사라진다
        group_compare = True
        if kind != "compare":
            fix("type", "compare", "묶음 안 지역별 비교")
            kind = "compare"
    elif not_composition and kind == "rank":
        grounding._region_list(question, parsed, fix)
    parsing._apply_time(question, parsed, fix, today)
    by_region_change = (
        not is_comp and not group_compare and grounding._read_region_list(question, parsed, fix)
    )
    reading._read_question(question, parsed, fix)
    # 질문 문장으로 읽은 유형(순위 · 추이 · 원인)을 아래 시점 보정이 그대로 본다
    kind = parsed.get("type")

    gender_question = HOUSEHOLD_MEMBER_GENDER.sub("가구", question)
    if sp and sp["name"] in BIRTH_RATIO_OPPOSITE:
        if birth_ratio_base is not None and sp["name"] == birth_ratio:
            parsed["birth_ratio_base"] = birth_ratio_base
        if parsed.get("sex") != "계":
            fix("sex", "계", "출생성비의 성별은 분자와 분모에 적용")
        parsed.pop("split_sex", None)
    else:
        words = BIRTH_GENDER_WORDS if agegroup.BIRTH.search(question) else GENDER_WORDS
        genders = [sex for sex, pattern in words.items() if pattern.search(gender_question)]
        if len(genders) == 1 and (
            parsed.get("sex") in (None, "", "계") or gender_question != question
        ):
            fix("sex", genders[0], "질문의 성별 표현")
        both = len(genders) == 2 or (not genders and SEX_SPLIT.search(gender_question))
        if parsed.get("sex") in ("남", "여"):
            if both:
                fix("sex", "계", "남녀를 함께 물음")
            elif not genders and not SEX_IMPLIED.search(gender_question):
                fix("sex", "계", "성별을 말하지 않음")
        if both and kind != "composition" and not SEX_TOTAL.search(gender_question):
            parsed["split_sex"] = True
            if kind == "compare" and len(parsed.get("regions") or []) == 1:
                fix("type", "value", "한 지역의 남녀 비교")
    mref = monthref.find(question)
    if mref and "y0" not in mref and parsed.get("type") in (None, "value", "other"):
        fix("months", [mref["m0"], mref["m1"]], f"'{mref['expr']}' = 달 묶음 합")
    if (
        kind == "composition"
        and parsed.get("by") not in ("sex", AGE_SEX)
        and SEX_SPLIT.search(gender_question)
    ):
        fix("by", "sex", "질문의 남녀 구성 표현")

    grounding._full_region_names(question, parsed, fix)
    grounding._rank_in_province(question, parsed, fix)
    grounding._ground_regions(question, parsed, fix)

    if NATIONWIDE.search(question) and kind not in NO_REGION_TYPES:
        regions = parsed.get("regions") or []
        if not regions or all(r in NATIONAL_NAMES for r in regions):
            fix("regions", ["전국"], "질문의 전국 표현")

    years = {int(y) for y in YEAR.findall(question)}
    spans = slots.decades(question, today)
    has_abs_year = bool(years or spans)
    single = len(years) == 1 and not SPAN.search(question) and not SINCE.search(question)
    if (
        single
        and not by_region_change
        and parsed.get("type") not in ("trend", "other", "parse_error")
    ):
        year = years.pop()
        if parsed.get("year") != year:
            fix("year", year, "질문의 연도")
    if (
        parsed.get("type") == "compare"
        and not by_region_change
        and not (parsed.get("start_year") and parsed.get("end_year"))
        and (m := SPAN.search(question))
        and int(m[1]) != int(m[3])
    ):
        # (12/01) 'A년과 B년 비교'인데 질문 이해가 연도 하나만 준 경우: 두 연도는 질문에 글자로
        # 있으니 코드가 읽는다. 같은 질문에 질문 이해가 한 번은 기간으로, 한 번은 연도 하나로 읽어
        # 답이 '한 해 값'으로 흔들렸다. 뒤의 _one_region_years 가 추이(두 시점 비교)로 바꾼다
        y0, y1 = sorted((int(m[1]), int(m[3])))
        fix("start_year", y0, "질문의 두 연도")
        fix("end_year", y1, "질문의 두 연도")
        if parsed.get("year") != y1:
            fix("year", y1, "질문의 두 연도 (끝 해)")

    if (
        not by_region_change
        and not has_abs_year
        and not timeref.SPAN_UNTIL.search(question)
        and (ref := timeref.resolve(question, today))
    ):
        if ref.open_end:
            if parsed.get("start_year") != ref.year:
                fix("start_year", ref.year, ref.describe(today))
            if parsed.get("end_year"):
                fix("end_year", None, "'부터'는 최신 연도까지")
            if kind == "value":
                fix("type", "trend", "기간의 변화를 물음")
                kind = "trend"
        elif kind not in ("trend", "other", "parse_error") and parsed.get("year") != ref.year:
            fix("year", ref.year, ref.describe(today))
        elif (
            kind == "trend"
            and not CHANGE_ASK.search(question)
            and not SPAN.search(question)
            and len(parsing._word_years(parsed)) < 2
        ):
            # 한 시점('작년에')만 말하고 변화를 묻지 않았는데 HCX가 추이로 읽은 경우
            # ("작년에 이사 들어온 사람이 나간 사람보다 많아?").
            # 낱말 시점이 둘("작년에 … 재작년이랑 비교하면")이면 _apply_time 의 시작 · 끝을 둔다
            fix("type", "value", "한 시점만 물음 (변화를 묻는 말 없음)")
            kind = "value"
            if parsed.get("year") != ref.year:
                fix("year", ref.year, ref.describe(today))
        elif (
            kind == "trend"
            and not SPAN.search(question)
            and parsing._word_years(parsed) == {ref.year}
        ):
            # 낱말 시점 하나에 변화를 물었다('작년에 얼마나 줄었어?' · '작년 한 해 감소 폭'):
            # 그해 한 해의 변화 = 전년 대비
            if parsed.get("year") != ref.year:
                fix("year", ref.year, ref.describe(today))
            if parsed.get("start_year") != ref.year - 1:
                fix("start_year", ref.year - 1, f"{ref.describe(today)}의 한 해 변화")
            if parsed.get("end_year") != ref.year:
                fix("end_year", ref.year, f"{ref.describe(today)}의 한 해 변화")
    if spans and kind in ("value", "trend", "compare"):
        said = {int(y) for y in YEAR.findall(question)}
        start = min([lo for lo, _ in spans] + list(said))
        end = max([hi for _, hi in spans] + list(said))
        if kind != "trend":
            fix("type", "trend", "연대는 기간")
            kind = "trend"
        if parsed.get("start_year") != start:
            fix("start_year", start, "질문의 연대")
        if parsed.get("end_year") != end:
            fix("end_year", end, "질문의 연대")
        if parsed.get("year"):
            fix("year", None, "질문의 연대")
    born = slots.birth_years(question) - {int(y) for y in YEAR.findall(question)}
    if _about_births(parsed):
        born = set()  # 출생 지표는 '년생'의 연도가 조회 연도 (지우지 않는다)
    born_keys = [k for k in ("year", "start_year", "end_year") if parsed.get(k) in born]
    for key in born_keys:
        fix(key, None, "'년생'은 출생 연도 → 자료 마지막 해")
    if (
        not by_region_change
        and not born_keys
        and not has_abs_year
        and not patterns._says_year(question)
        and parsed.get("year")
    ):
        fix("year", None, "연도를 말하지 않음 → 자료 마지막 해")

    regions = parsed.get("regions") or []
    if len(regions) > 1:
        if parsed.get("type") == "value" and parsed.get("aggregate") != "sum":
            fix("type", "compare", "지역이 여럿인데 합계를 묻지 않음")
        elif (
            parsed.get("type") == "compare"
            and parsed.get("aggregate") == "sum"
            and not parsed.get("group")
        ):
            fix("type", "value", "여러 지역의 합계를 물음")
        elif parsed.get("type") == "compare" and _over_period(question, parsed):
            fix("type", "trend", "기간 동안 여러 지역을 견줌")

    names = measures.asked_indicators(question)
    if (
        len(names) <= 1
        and parsed.get("type") in ("value", "trend", "compare")
        and (other := measures.unlisted_measure(question))
    ):
        parsed["also_asked"] = other
        _hard_ungrounded(parsed, "다른 지표도 함께 물음")
        rest = question.replace(other, " ")
        if (
            (parsed.get("ages") or parsed.get("age_group"))
            and measures._says_age(other)
            and not measures._says_age(rest)
        ):
            parsed["also_asked_ages"] = {k: parsed.get(k) for k in ("ages", "age_group")}
            if note := parsed.pop("age_note", None):
                parsed["also_asked_ages"]["age_note"] = note
            fix("ages", None, "연령은 함께 물은 지표의 조건")
            parsed["age_group"] = None
    # 목록(rank)도 지표마다 따로 계산해 합친다 ('경기도 시군별 출생아 수와 사망자 수 비교')
    if len(names) > 1 and parsed.get("type") in ("value", "trend", "compare", "rank"):
        parsed["indicators"] = names
    elif (
        BIRTH_PER_WOMAN.search(question)
        and re.search(r"낳", question)
        and parsed.get("indicator") in (None, "합계출산율", "출생아 수", "조출생률", *BIRTH_TOPIC)
    ):
        if parsed.get("indicator") != "합계출산율":
            fix("indicator", "합계출산율", "'한 명이 몇 명 낳는지'는 합계출산율")
        parsed["term"] = "합계출산율"
        parsed["grounded"] = True
        parsed.pop("ungrounded_by", None)
        parsed.setdefault("asked", {})["birth_explain"] = True
    elif BIRTH_HOW_MANY.search(question) and not BIRTH_CLEAR.search(question):
        if parsed.get("indicator") in (None, "합계출산율", "출생아 수", "조출생률", *BIRTH_TOPIC):
            fix("indicator", "합계출산율", "'얼마나 낳아'는 합계출산율 + 출생아 수")
            parsed["term"] = "합계출산율"
            parsed["grounded"] = True
            parsed.pop("ungrounded_by", None)
            parsed.pop("unsupported", None)
            if parsed.get("type") in (None, "other", "parse_error"):
                fix("type", "value", "'얼마나 낳아'")
            if parsed.get("type") in ("value", "trend", "compare"):
                parsed["indicators"] = ["합계출산율", "출생아 수"]
                parsed.setdefault("asked", {})["birth_pair"] = True

    _sex_share(question, parsed, fix)
    region_share.read(question, parsed, fix)
    if parsed.get("group") and parsed.get("type") == "value" and not parsed.get("region_share"):
        parsed["aggregate"] = "sum"  # 구성비로 읽었다가 값으로 고친 질문도 묶음 하나의 값
    _cross(question, parsed, fix)
    per_base = patterns.asks_per_base(question)
    if per_base and not parsed.get("cross") and not parsed.get("indicators"):
        # 기준 N명당 값을 물었는데 건수 지표로 읽었고 두 지표 나누기로도 잇지 못했다:
        # 사전 답(건수)은 물은 값이 아니다. 표 경로가 비율 표 · 비율 칸을 찾게 넘긴다
        chosen_spec = indicators.spec(parsed.get("indicator") or "")
        if chosen_spec is not None and lookup.kind_of(chosen_spec) == "count":
            _hard_ungrounded(parsed, "기준 N명당 값을 물었는데 건수 지표")
    _change_rank(question, parsed, fix)
    _region_mean(question, parsed, fix)
    other_axis = OTHER_AXIS.search(question) and not AXIS_REGION.search(question)
    if parsed.get("type") == "rank" and other_axis:
        parsed["rank_axis"] = OTHER_AXIS.search(question)[1]
        _hard_ungrounded(parsed, "순위 축이 지역이 아님")
    if housing := patterns.housing_population_condition(question):
        parsed["housing_condition"] = housing
    _one_region_years(question, parsed, fix)
    measures._scope_pairs(question, parsed, fix)
    if (
        (routes := _movement_routes(question))
        and not parsed.get("indicators")
        and not parsed.get("cross")
        and parsed.get("type") in ("value", "compare", "trend")
    ):
        route = routes[0]
        parsed["movement_route"] = route
        fix("indicator", "이동자 수", "전출지와 전입지를 함께 물음")
        places = list(dict.fromkeys(place for r in routes for place in r))
        fix("regions", places, "질문의 전출지와 전입지")
        if len(routes) > 1 and parsed.get("type") != "trend":
            # 경로 여럿('부산에서 경남으로 · 경남에서 부산으로'): 경로마다 값을 내어 견준다.
            # 첫 경로 하나로 답하면 견줄 다른 방향이 말없이 빠진다
            parsed["movement_routes"] = routes
            fix("type", "compare", "이동 경로 여럿을 견줌")
        elif parsed.get("type") != "trend":
            fix("type", "value", "한 이동 경로의 값")
        parsed["grounded"] = True
        parsed.pop("unsupported", None)
        if MOVE_REASON_SCOPE.search(question):
            reasons = {indicators._norm(word) for word in MOVE_REASON.findall(question)}
            parsed["movement_reason"] = next(iter(reasons)) if len(reasons) == 1 else ""
        if PCT_ASK.search(question):
            parsed["movement_ratio"] = True
    elif (
        (one_end := _movement_one_end(question))
        and not parsed.get("indicators")
        and not parsed.get("cross")
        and parsed.get("type") in ("value", "compare", "rank")
    ):
        # 한쪽 끝(전출지 또는 전입지)만 정하고 다른 쪽을 순위로 물었다: 그 끝에서 오간 이동자 수의
        # 시도 순위 ('서울에서 전출한 사람들이 가장 많이 옮겨 간 시도 세 군데')
        parsed["movement_route"] = one_end
        fix("indicator", "이동자 수", "한쪽 끝을 정한 이동의 다른 쪽 순위")
        if parsed.get("type") != "rank":
            fix("type", "rank", "한쪽 끝을 정한 이동의 다른 쪽 순위")
        fix("regions", [r for r in one_end if r], "질문의 전출지 · 전입지")
        if parsed.get("level") != "시도":
            fix("level", "시도", "전출지 · 전입지별 이동은 시도 단위")
        parsed["grounded"] = True
        parsed.pop("unsupported", None)
    if mref and "y0" in mref and parsed.get("type") in ("value", "trend", "compare"):
        fix("type", "value", "시작 연월부터 종료 연월까지의 합계")
        fix("start_year", mref["y0"], "질문의 시작 연월")
        fix("end_year", mref["y1"], "질문의 종료 연월")
        fix("year", mref["y1"], "질문의 종료 연월")
        fix("months", [mref["m0"], mref["m1"]], "질문의 월 범위")
        parsed["dated_months"] = True
        parsed.pop("months_each", None)
        parsed.setdefault("asked", {})["latest"] = False
        _stock_months(parsed, fix)
        if fixes:
            parsed["corrections"] = fixes
        return parsed
    many_regions = len(parsed.get("regions") or []) > 1
    # 묶음마다 달을 정했으면 ('2020년 3월 서울 … 2025년 5월 부산') 질문 전체의 달로 다시 읽지 않는다
    pair_months = any(len(p) > 2 for p in parsed.get("pairs") or [])
    if parsed.get("months") and (parsed.get("type") != "value" or many_regions):
        fix("months_each", [list(parsed["months"][:2])], "달 범위를 지역 비교 · 순위에도")
        parsed["months"] = None
    each = (
        []
        if pair_months
        else computing.months_asked(question) or computing._month_ends(question, parsed)
    )
    if not parsed.get("months") and each and computing._month_points_ok(question, parsed):
        parsed["months_each"] = each
        if len(each) > 1 and many_regions:
            if parsed.get("type") != "compare":
                fix("type", "compare", "달마다 지역끼리 견줌")
        elif len(each) > 1 and parsed.get("type") in ("compare", "trend"):
            fix("type", "value", "달마다 값 (달끼리 견줌)")
        elif many_regions and parsed.get("type") == "value":
            fix("type", "compare", "여러 지역의 달 값")
        elif parsed.get("type") == "trend" and not parsed.get("start_year"):
            fix("type", "value", "한 해의 달")
    _stock_months(parsed, fix)
    if fixes:
        parsed["corrections"] = fixes
    return parsed


def _each_month_end(q, spans):
    """인구 계산 지표는 한 시점(그달 말)의 값이라 달을 더하지 않는다: 달 범위('1~3월')는
    달마다 그달 말 값이다. 추이는 그대로. 나눌 것이 없으면 None"""
    sp = indicators.spec(q.get("indicator") or "")
    if not (sp and sp.get("method") == "computed") or q.get("type") == "trend":
        return None
    if all(a == b for a, b in spans):
        return None
    return [[m, m] for m in dict.fromkeys(m for a, b in spans for m in range(a, b + 1))]


def _stock_months(parsed, fix):
    """한 해 안의 달 범위를 물은 인구 질문 ('2024년 1~3월 서울 인구') → 달마다 그달 말 값.
    해를 넘는 연월 범위는 그대로"""
    spans = [parsed["months"][:2]] if parsed.get("months") else []
    spans += list(parsed.get("months_each") or [])
    y0, y1 = parsed.get("start_year"), parsed.get("end_year")
    if (y0 and y1 and y0 != y1) or not (each := _each_month_end(parsed, spans)):
        return
    fix("months_each", each, "인구는 그달 말 값이라 달마다")
    parsed["months"] = None
    parsed.pop("dated_months", None)
    if y0 and y0 == y1:
        parsed["start_year"] = parsed["end_year"] = None
    if len(parsed.get("regions") or []) > 1 and parsed.get("type") == "value":
        fix("type", "compare", "여러 지역의 달 값")


def _movement_routes(question):
    """질문의 '○○에서 △△로' 이동 경로들 (말한 차례대로, 같은 경로는 한 번)"""
    if not MOVE_WORD.search(question) or MOVE_OTHER_TOPIC.search(question):
        return []
    mentions = indicators.region_mentions(question)
    routes = []
    for (_, end, origin), (start, dest_end, destination) in zip(
        mentions, mentions[1:], strict=False
    ):
        route = [origin, destination]
        if (
            question[end:start].strip() == "에서"
            and MOVE_TO.match(question, dest_end)
            and route not in routes
        ):
            routes.append(route)
    return routes


# '서울에서 전출한 사람들이 … 옮겨 간 시도' · '경기로 이사 온 사람은 어디에서 왔어'
FROM_END = re.compile(r"\s*에서\s*(?:\S+\s*){0,3}?(?:전출|이사|이주|떠나|떠난|빠져|옮겨|나간|간\s)")
TO_END = re.compile(r"\s*(?:으로|로)\s*(?:\S+\s*){0,3}?(?:전입|이사|이주|옮겨|온\s|들어)")
OTHER_END = re.compile(r"어디(?:로|에서|서)|어느\s*(?:시도|지역|곳)")


def _movement_one_end(question):
    """전출지나 전입지 하나만 말하고 다른 쪽 지역을 순위로 묻는 이동 질문이면
    [전출지, None] 또는 [None, 전입지]"""
    if not MOVE_WORD.search(question) or MOVE_OTHER_TOPIC.search(question):
        return None
    mentions = indicators.region_mentions(question)
    if len(mentions) != 1:
        return None
    rest = question[mentions[0][1] :]
    if not (RANK_ASK.search(question) or OTHER_END.search(question)):
        return None
    if FROM_END.match(rest):
        return [mentions[0][2], None]
    if TO_END.match(rest):
        return [None, mentions[0][2]]
    return None


def _one_region_years(question, parsed, fix):
    """두 연도 비교를 추이로 해석해 화면에도 기간을 표시한다. 지역이 여럿이면 지역별 추이로
    (끝 해 하나만 견주면 물은 시작 해가 말없이 빠진다)"""
    y0, y1 = parsed.get("start_year"), parsed.get("end_year")
    if not (
        parsed.get("type") == "compare"
        and len(parsed.get("regions") or []) >= 1
        and y0
        and y1
        and y0 != y1
        and not parsed.get("split_sex")
        and not parsed.get("indicators")
        and not parsed.get("group")
    ):
        return
    years = {int(year) for year in patterns.YEAR_NUMBER.findall(question)}
    years |= slots.short_years(question)
    years.update(ref["year"] for ref in parsed.get("time_refs") or [] if ref.get("year"))
    if {y0, y1} <= years:
        one = len(parsed["regions"]) == 1
        fix("type", "trend", f"{'한 지역' if one else '지역마다'}의 두 연도 비교는 그 기간의 추이")
        parsed["two_points"] = [y0, y1]


def _change_rank(question, parsed, fix):
    if parsed.get("cross") or not (m := CHANGE_RANK.search(question)):
        return
    if YEAR_ASKED.search(question):
        return
    many = parsed.get("top") or AXIS_REGION.search(question)
    if parsed.get("type") not in ("rank", "compare", "value", None) and not (
        parsed.get("type") == "trend" and many
    ):
        return
    parsed["rank_by"] = "decrease" if DECREASE_WORDS.search(m[0]) else "increase"
    if parsed.get("type") != "rank":
        fix("type", "rank", "변화량이 큰 지역을 물음")
    names = {name for *_, name in indicators.find_in_text(question)}
    if names == {"총인구"} and parsed.get("indicator") != "총인구":
        fix("indicator", "총인구", "'인구'의 변화량")
        parsed["grounded"] = True
        parsed.pop("ungrounded_by", None)


REGION_MEAN = re.compile(
    r"(시도|광역|시군구|구|군|지역|도시)\s*(별|들|마다)?\s*(의\s*)?평균(?!\s*(과|보다|이랑|대비))"
)


def _region_mean(question, parsed, fix):
    if parsed.get("cross") or parsed.get("rank_by") or not (m := REGION_MEAN.search(question)):
        return
    if parsed.get("type") not in ("value", "rank", "compare", None):
        return
    regions = [r for r in parsed.get("regions") or [] if r != "전국"]
    sido = parsed.get("sido")
    level = "시도" if m[1] in ("시도", "광역") or not (regions or sido) else "시군구"
    parsed["region_mean"] = True
    if parsed.get("type") != "rank":
        fix("type", "rank", "여러 지역 값의 평균")
    if parsed.get("level") != level:
        fix("level", level, "평균할 지역 수준")
    parsed["top"] = None
    if level == "시군구" and not sido and regions:
        fix("sido", regions[0], "평균할 범위")
    if level == "시도" and sido:
        fix("sido", None, "시도 평균")
    if parsed.get("regions"):
        fix("regions", [], "지역 평균")


def _mean_of_regions(q):
    r = computing._compute({**q, "region_mean": False, "top": None, "target": None})
    rows = [x for x in r.get("ranking") or [] if x.get("value") is not None]
    if r.get("status") != "ok" or not rows:
        return r
    mean = sum(x["value"] for x in rows) / len(rows)
    within = (q.get("regions") or [None])[0] or q.get("sido")
    if within:
        within = (indicators.resolve_region(within) or {}).get("display") or within
    scope = f"{within} " if within else ""
    unit_name = indicators.rank_level(q.get("level") or "시도")
    out = {k: v for k, v in r.items() if k not in ("ranking", "order", "level", "total_regions")}
    out.update(
        value=round(mean, 1 if r.get("kind") == "count" else 2),
        kind="value" if r.get("kind") == "count" else r.get("kind"),
        region=f"{scope}{len(rows)}개 {unit_name} 평균",
        formula=f"{len(rows)}개 {unit_name} 값의 합 ÷ {len(rows)} (단순 평균)",
    )
    return out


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


# 전체 인구의 성별 비율만 말한 이름 ('여성 비율' · '총인구 중 남자 비율')
SEX_SHARE = re.compile(
    r"(?:(?:총|전체)?\s*인구\s*(?:중|가운데)\s*)?(여성|여자|남성|남자)\s*(?:인구\s*)?(?:의\s*)?(?:비율|비중)"
)
# 전체 인구가 아닌 대상 안의 비율 ('1인 가구 중 여성 비율'): 앞에 인구 · 지역 말고 다른 말이 온다
SHARE_OF_OTHER = re.compile(r"(?<!인구)\s*(?:중|가운데)(?:에서?)?\s*(?:여성|여자|남성|남자)")


SEX_COUNT = re.compile(r"(?:총|전체)?\s*(여성|여자|남성|남자)\s*(?:총\s*)?인구(?:\s*수)?")


def _sex_share(question, parsed, fix):
    """'여성 비율이 가장 높은 시도': 전체 인구 중 한 성별의 비율은 주민등록인구로 바로 계산한다"""
    name = indicators.without_national(parsed.get("indicator") or "").strip()
    if one := SEX_COUNT.fullmatch(name):
        fix("indicator", "총인구", "한 성별의 인구")
        parsed.update(sex=one[1][0], term="총인구", grounded=True)
        for key in ("unsupported", "ungrounded_by"):
            parsed.pop(key, None)
        return
    said = SEX_SHARE.fullmatch(name)
    if said is None or SHARE_OF_OTHER.search(question) or parsed.get("cross"):
        return
    named = {name for *_, name in indicators.find_in_text(question)}
    if parsed.get("ages") or parsed.get("age_group") or named - {"총인구", *indicators.SEX_SHARES}:
        return
    if measures.population_modifier(question):
        return
    sex = "여자" if said[1][0] == "여" else "남자"
    if parsed["indicator"] != f"{sex} 인구 비율":
        fix("indicator", f"{sex} 인구 비율", "전체 인구 중 한 성별의 비율")
    if parsed.get("sex") != "계":
        fix("sex", "계", "성별은 지표에 들어 있음")
    if parsed.get("type") == "composition":
        fix("type", "rank" if BY_REGION.search(question) else "value", "한 성별의 비율")
        if parsed["type"] == "rank":
            fix("regions", [], "지역별 비율")
    parsed.update(term=f"{sex} 인구 비율", grounded=True, by=None)
    for key in ("unsupported", "ungrounded_by", "split_sex"):
        parsed.pop(key, None)


def _cross(question, parsed, fix):
    if parsed.get("indicator") == indicators.AGE_SHARE:
        return  # 총인구로 나누는 계산이 지표 안에 있다
    found = cross_indicator.detect(question) or cross_indicator.detect_partial(question)
    if found is None or parsed.get("type") == "causal":
        return
    if parsed.get("type") == "composition":
        # 'A 중 B가 차지하는 비중'처럼 다른 지표 안의 비중이면 두 지표를 나눈 값이다.
        # 한 지표를 항목으로 나눈 구성(연령대 · 남녀)은 두 지표가 아니라 여기 오지 않는다
        if found.form != "within" or found.num == found.den:
            return
        fix("type", "value", "다른 지표 안의 비중 (두 지표를 나눈 값)")
    if parsed.get("region_share"):
        return  # '강남3구 인구'를 다른 지표로 읽어 두 지표를 나누면 지역의 비중이 아니다
    if found.official:
        if parsed.get("indicator") != found.official:
            fix("indicator", found.official, f"{found.formula}의 공식 지표")
    else:
        fix("indicator", found.name, f"두 지표를 나눈 값 ({found.formula})")
        parsed["cross"] = found.as_dict()
    if found.operand_years:
        fix("type", "value", "명시한 두 연도의 값으로 하는 계산")
    elif parsed.get("type") in (None, "other", "parse_error"):
        fix("type", "trend" if parsed.get("start_year") else "value", "두 지표를 나눈 값")
    elif parsed.get("type") == "compare" and len(parsed.get("regions") or []) <= 1:
        fix("type", "value", "'대비'는 두 지표를 나눈 것 (비교할 지역이 하나)")
    parsed["term"] = found.official or found.name
    parsed["indicators"] = None
    asked = parsed.setdefault("asked", {})
    if (
        parsed.get("type") in patterns.LATEST_KINDS
        and not parsed.get("year")
        and "latest" not in asked
    ):
        # 연도를 말하지 않았으면 두 지표 모두 각자 마지막 해로 본다 (아래 계산이 같은 해로 맞춘다).
        # 질문 이해가 사전에 없는 비율 이름으로 읽어 앞 단계(_read_question)가 표시하지 못한 경우
        asked["latest"] = True
    parsed["grounded"] = True
    parsed.pop("ungrounded_by", None)
    parsed.pop("unsupported", None)
    if (found.plus or found.form == "sum") and not parsed.get("group"):
        parsed.pop("aggregate", None)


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
