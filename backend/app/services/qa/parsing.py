"""나이·출생 성비·조사 종류·시점 같은 조건을 문장에서 읽는 함수."""

import logging
import re
from datetime import date
from importlib import import_module

from app.services.language import agegroup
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
    BIG_UNITS,
    BIRTH_RATIO_OPPOSITE,
    BIRTH_RATIO_REFERENCE,
    BIRTH_SEX_RATIO,
    BIRTH_SEX_RATIO_WORDS,
    BIRTH_WORDS,
    CHANGE_ASK,
    DECADE_PART,
    FEMALE_BIRTH_WORDS,
    MALE_BIRTH_WORDS,
    NATIVE_PARTS,
    PCT_ASK,
    REGISTERED_POPULATION,
    REVERSE_BIRTH_SEX_RATIO,
    SINO_DIGITS,
    SMALL_UNITS,
    SURVEY_ASK,
    YEAR,
)
from app.services.retrieval import slots
from app.services.statistics import indicators, lookup

logger = logging.getLogger(__name__)


def extract_ages(question):
    bands = []
    for _, _, band in age_spans(agegroup.native_to_digits(question)):
        if band not in bands:
            bands.append(band)
    return bands


AGE_LIST_JOIN = re.compile(r"(?:[·,]|이랑|하고|또는|및|랑|[과와])\s*$")


def resolved_ages(question: str) -> list[list[int | None]]:
    text = agegroup.native_to_digits(question)
    spans = [(a, b, tuple(band), True) for a, b, band in age_spans(text)]
    spans += [(a, b, (ref.lo, ref.hi), False) for a, b, ref in agegroup.spans(text)]
    groups = [[]]
    end = 0
    for start, stop, band, numeric in sorted(spans, key=lambda span: span[0]):
        if groups[-1] and AGE_LIST_JOIN.search(text[end:start]):
            groups.append([])
        groups[-1].append((band, numeric))
        end = max(end, stop)
    bands = {}
    for group in groups:
        use_numeric = any(numeric for _, numeric in group)
        bands.update(dict.fromkeys(band for band, numeric in group if numeric == use_numeric))
    return [list(band) for band in bands]


def age_spans(question):
    found, covered = [], []

    def add(m, band):
        if not any(a < m.end() and m.start() < b for a, b in covered):
            covered.append(m.span())
            found.append((m.start(), m.end(), band))

    for m in agegroup.AGE_OVER_UNDER.finditer(question):
        add(m, [agegroup.lower_age(m[1], m[2]), int(m[3]) - (m[4] == "미만")])
    for m in AGE_RANGE.finditer(question):
        add(m, [int(m[1]), int(m[2])])
    for m in AGE_SPAN.finditer(question):
        lo, hi = int(m[1]), int(m[2] or m[3])
        if lo < hi:
            add(m, [lo, hi])
    for m in AGE_DECADE_SPAN.finditer(question):
        if int(m[1]) % 10 == 0 and int(m[2]) % 10 == 0 and int(m[1]) < int(m[2]):
            add(m, [int(m[1]), int(m[2]) + 9])
    for m in agegroup.AGE_OVER.finditer(question):
        add(m, [agegroup.lower_age(m[1], m[2]), None])
    for m in AGE_UNDER.finditer(question):
        add(m, [0, int(m[1]) - 1])
    for m in agegroup.AGE_NOT_YET.finditer(question):  # "스무 살 안 됐는데": 20세 미만
        add(m, [0, int(m[1]) - 1])
    for m in AGE_UNDER_EQ.finditer(question):
        add(m, [0, int(m[1])])
    for m in AGE_DECADE_RANGE.finditer(question):
        if int(m[1]) % 10 == 0 and int(m[2]) % 10 == 0:
            add(m, [int(m[1]), int(m[2]) + 9])
    for m in AGE_DECADE_OVER.finditer(question):
        if int(m[1]) % 10 == 0:
            add(m, [int(m[1]), None])
    for m in AGE_DECADE_PART.finditer(question):
        if int(m[1]) % 10 == 0:
            lo, hi = DECADE_PART[m[2]]
            add(m, [int(m[1]) + lo, int(m[1]) + hi])
    for m in AGE_DECADE.finditer(question):
        if int(m[1]) % 10 == 0:
            add(m, [int(m[1]), int(m[1]) + 9])
    return sorted(found, key=lambda x: x[0])


MEANING_TAIL = re.compile(
    r"(?:이?란|[이가은는]|의|을|를)?(?:무슨|어떤)?(?:뭐|무엇|뭔|뭘|뜻|의미|정의|말이|개념|설명)"
)


def asks_meaning(question: str) -> str | None:
    """값이 아니라 뜻을 물은 사전 지표 ('합계출산율이 뭐야?')"""
    text = "".join(question.split())
    return next(
        (
            name
            for _, end, name in indicators.find_in_text(question)
            if MEANING_TAIL.match(text[end:])
        ),
        None,
    )


def birth_ratio_count(text: str) -> int:
    text = re.sub(r"[\s,]", "", text)
    sign = -1 if text.startswith("-") else 1
    text = text.lstrip("+-")
    if (native := NATIVE_PARTS.fullmatch(text)) and text:
        return agegroup.NATIVE_TENS.get(native["tens"], 0) + agegroup.NATIVE_UNITS.get(
            native["units"], 0
        )
    # 앞 수가 없으면('천', '만') 1이지만 0이라고 썼으면('0천') 0이다
    # (0명 기준은 계산 단계가 거절한다)
    total = part = 0
    digit: int | None = None
    for token in re.findall(r"\d+|\D", text):
        if token.isdigit():
            digit = int(token)
        elif token in SINO_DIGITS:
            digit = SINO_DIGITS[token]
        elif token in SMALL_UNITS:
            part += (1 if digit is None else digit) * SMALL_UNITS[token]
            digit = None
        else:
            said = part or digit is not None
            total += (part + (digit or 0) if said else 1) * BIG_UNITS[token]
            part, digit = 0, None
    return sign * (total + part + (digit or 0))


def birth_sex_ratio_reference(question: str) -> tuple[str, int] | None:
    for reference in BIRTH_RATIO_REFERENCE.finditer(question):
        sex = reference["sex"]
        if sex in ("남자", "여자") and not (
            reference["child"] or BIRTH_WORDS.search(question) or "신생아" in question
        ):
            continue
        male_base = sex in ("남아", "남자", "아들")
        numerator = FEMALE_BIRTH_WORDS if male_base else MALE_BIRTH_WORDS
        if re.search(numerator, question) or BIRTH_SEX_RATIO_WORDS.search(question):
            name = REVERSE_BIRTH_SEX_RATIO if male_base else BIRTH_SEX_RATIO
            return name, birth_ratio_count(reference["count"])
    return None


def birth_ratio_label(indicator: str | None, base: int | None) -> str | None:
    if indicator not in BIRTH_RATIO_OPPOSITE or base is None or base == 100:
        return indicator
    denominator, numerator = (
        ("남아", "여아") if indicator == REVERSE_BIRTH_SEX_RATIO else ("여아", "남아")
    )
    return f"{denominator} {base:,}명당 {numerator} 수"


def _pick_indicator(question, names):
    if len(names) == 1:
        return next(iter(names))
    rest = names - {"총인구"}
    if len(rest) == 1:
        return next(iter(rest))
    if PCT_ASK.search(question):
        ratio = {
            n for n in rest if lookup.kind_of(indicators.specs()[n]) in ("ratio", "composition")
        }
        if len(ratio) == 1:
            return next(iter(ratio))
    return None


RELATIVE_YEAR = {"재작년": 2, "작년": 1, "지난해": 1, "전년": 1, "올해": 0, "금년": 0}


def _said_years(question: str, today: date) -> list[int]:
    years = [int(y) for y in YEAR.findall(question)]
    for word, back in RELATIVE_YEAR.items():
        if word in question:
            years.append(today.year - back)
            question = question.replace(word, " ")
    return years


def _past_foreign_residents(question: str, today: date) -> bool:
    years = _said_years(question, today)
    if not years:
        return False
    try:
        table = indicators.spec("외국인주민 수")["sources"][0]["table"]
        last = lookup._table(table).get("end_year")
    except Exception:
        logger.exception("외국인주민 수 수록 연도 확인 실패")
        return False
    return bool(last) and max(years) > int(last)


def stage_asked(question: str) -> bool:
    text = indicators._norm(question)
    for start, end, name in indicators.find_in_text(question):
        terms = (indicators.spec(name) or {}).get("stage_terms") or []
        if text[start:end] in {indicators._norm(term) for term in terms}:
            return True
    return False


def _only_basis_terms(question: str, name: str) -> bool:
    """질문에서 그 지표를 가리킨 말이 모두 기준이 여럿인 말(basis_terms: '외국인 수' ·
    '외국인 몇 명')인가. 지표 이름 그대로('외국인주민 수')를 말했으면 False"""
    sp = indicators.spec(name) or {}
    terms = {indicators._norm(t) for t in sp.get("basis_terms") or []}
    text = indicators._norm(question)
    hits = [text[a:b] for a, b, n in indicators.find_in_text(question) if n == name]
    return bool(hits) and all(h in terms for h in hits)


def _both_sides(current: str | None, name: str, question: str) -> bool:
    sp = indicators.spec(current) if current else None
    formula = (sp or {}).get("formula") or ""
    if "−" not in formula or "÷" in formula:
        return False
    stems = [x.strip() for x in formula.split("−")]
    stem = re.sub(r"자?\s*수$", "", name).strip()
    if not stem or stem not in stems:
        return False
    text = re.sub(r"\s+", "", question)
    aliases = indicators._alias_map()
    for other in (x for x in stems if x != stem):
        words = [
            re.sub(r"\s*(수|몇|이\s*몇|들\s*몇)$", "", a)
            for n, al in aliases.items()
            if n.startswith(other)
            for a in [n, *al]
        ]
        if not any(len(w) >= 2 and re.sub(r"\s+", "", w) in text for w in words):
            return False
    return True


def same_family(a: str | None, b: str | None) -> bool:
    """두 지표가 사전에서 같은 묶음(family)인가: 같은 대상을 수와 비율로 잰 지표들
    ('1인 가구 수' · '1인 가구 비율', '다문화 혼인 건수' · '다문화 혼인 비중').
    묶음은 사전(catalog_notes.toml)에 직접 적는다. 이름이 비슷해도 다른 대상(전입 · 전출 · 순이동,
    외국인주민 · 등록외국인)은 묶지 않는다"""
    sa = indicators.spec(a) if a else None
    sb = indicators.spec(b) if b else None
    if sa is None or sb is None or sa["name"] == sb["name"]:
        return False
    return bool(sa.get("family")) and sa.get("family") == sb.get("family")


def _ratio_sibling(question, parsed, fix):
    current = indicators.canonical_name(parsed.get("indicator") or "")
    sp = indicators.spec(current) if current else None
    if sp is None or lookup.kind_of(sp) != "count":
        return None
    if not PCT_ASK.search(question) or CHANGE_ASK.search(question) or "전국" in question:
        return None
    if _within_after(question, current):
        # "1인 가구 중 여성 비율": 지표 안의 일부 비율이지 그 지표의 비율 지표(1인 가구 비율)가
        # 아니다. 사전은 그 지표의 수만 낼 수 있으니 표 경로(성별 · 연령 칸 비율)로 보낸다
        fix("unsupported", True, "지표 안의 일부 비율은 통계표의 칸으로 계산")
        return None
    base = re.sub(r"\s*수$", "", current)
    for name in (f"{base} 비율", f"{base} 비중"):
        # 별칭으로도 찾는다: '다문화 출생아 비중'은 '다문화 출생 비중'의 별칭이다
        sibling = indicators.canonical_name(name)
        if sibling and sibling != current and sibling in indicators.specs():
            fix("indicator", sibling, "비율(몇 프로)을 물음")
            return sibling
    return None


def _within_after(question, indicator):
    """지표 이름 · 별칭 바로 뒤에 '중 · 가운데'가 오는가 ("1인 가구 중 여성 비율")"""
    text = indicators._norm(question)  # find_in_text 의 위치는 공백을 뺀 문장 기준
    for _start, end, name in indicators.find_in_text(question) or []:
        if name == indicator and re.match(r"(?:중|가운데)", text[end:]):
            return True
    return False


def splits_after(question, indicator) -> bool:
    """지표 이름 · 별칭 뒤의 '중 · 가운데' 다음에 그 집단을 나눌 조건(성별 · 연령)이 오는가.
    "1인 가구 중 여성 비율"은 그 지표 안의 일부를 묻고, "30대 미혼 인구 중 비율"은 나눌 조건
    없이 그 지표 자체의 비율을 묻는다 (앞의 '30대'는 대상을 좁힌 조건이지 나눌 조건이 아니다)"""
    text = indicators._norm(question)
    for _start, end, name in indicators.find_in_text(question) or []:
        if name != indicator or not (m := re.match(r"(?:중|가운데)", text[end:])):
            continue
        tail = text[end + m.end() :]
        if slots.MALE.search(tail) or slots.FEMALE.search(tail):
            return True
        if extract_ages(tail) or agegroup.resolve(tail):
            return True
    return False


def survey_said(question):
    return next((name for name, pat in SURVEY_ASK if pat.search(question or "")), None)


def without_survey(question):
    for _, pat in SURVEY_ASK:
        question = re.sub(
            rf"(?:{pat.pattern})\s*(?:기준(?:으로(?:는)?|의|은)?|으로|로)?", " ", question
        )
    return question


def survey_for(question, parsed):
    said = survey_said(question)
    sp = indicators.spec(parsed.get("indicator")) if said else None
    if not sp or len(parsed.get("indicators") or []) > 1:
        return None
    return said if said in indicators.alt_surveys(sp) else None


def survey_missing(question, parsed):
    said = survey_said(question)
    named = said and re.search(r"총조사|센서스|추계", question)
    sp = indicators.spec(parsed.get("indicator")) if named else None
    if not sp or len(parsed.get("indicators") or []) > 1:
        return None
    if said in indicators.alt_surveys(sp):
        return None
    own = indicators.source_surveys(sp)
    return said if own and said not in own else None


def _add_survey_conditions(question, parsed, asked):
    if survey := survey_for(question, parsed):
        asked["survey"] = survey
    elif missing := survey_missing(question, parsed):
        asked["survey_missing"] = missing
    if REGISTERED_POPULATION.search(question or ""):
        asked["registered_population"] = True


def set_survey(question, parsed):
    asked = {
        k: v
        for k, v in (parsed.get("asked") or {}).items()
        if k not in ("survey", "survey_missing", "registered_population")
    }
    _add_survey_conditions(question, parsed, asked)
    if asked:
        parsed["asked"] = asked
    else:
        parsed.pop("asked", None)
    return parsed


def _blank_to_none(parsed, fix):
    for key in ("year", "start_year", "end_year"):
        value = parsed.get(key)
        if isinstance(value, str) and value.strip().isdigit():
            value = parsed[key] = int(value.strip())
        real = isinstance(value, int) and not isinstance(value, bool) and value > 0
        if value is not None and not real:
            fix(key, None, "빈 값 정리")
    if parsed.get("sex") == "":
        fix("sex", "계", "빈 값 정리")


ENGLISH_POPULATION_ASK = re.compile(
    r"^\s*(?:(?:what\s+is|what['’]s|(?:show|tell)\s+me)\s+)?"
    r"(?:the\s+)?(?:total\s+)?population\s+(?:of|in)\s+(?P<region>[가-힣]+)"
    r"(?:\s+in\s+(?P<year>(?:19|20)\d{2}))?\s*[?!.]*\s*$",
    re.IGNORECASE,
)


def _localized_question(question):
    question = indicators.localize_region_names(question)
    if population := ENGLISH_POPULATION_ASK.fullmatch(question):
        region, year = population["region"], population["year"]
        when = f"{year}년 " if year else ""
        return f"{when}{region} 총인구 알려줘"
    return question


_MOVED = {
    "_apply_time": "app.services.qa.rules.period_parsing",
    "_drop_unsaid_years": "app.services.qa.rules.period_parsing",
    "_word_years": "app.services.qa.rules.period_parsing",
    "_year_vs_now": "app.services.qa.rules.period_parsing",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
