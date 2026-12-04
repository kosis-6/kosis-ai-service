"""LLM이 읽은 조건을 질문 문장에 맞춰 바로잡는 단계(correct)."""

import re
from datetime import date
from importlib import import_module

from app.services.calculation import computing
from app.services.language import agegroup
from app.services.qa import grounding, parsing, patterns
from app.services.qa.corrections import (
    indicator_correction,
    measure_correction,
    migration_correction,
    period_correction,
    scope_correction,
)
from app.services.qa.patterns import (
    BIRTH_SEX_RATIO,
    BIRTH_SEX_RATIO_WORDS,
    CAUSAL,
    CHANGE_ASK,
    COMPOSITION_WORDS,
    NATIONAL_NAMES,
    NATIONWIDE,
    PCT_ASK,
    SEX_WORD,
    STATS_WORDS,
    UNIT_SUFFIX,
    WHY_WORDS,
    YEAR,
)
from app.services.retrieval import slots
from app.services.review import substitute
from app.services.statistics import indicators


def _code_of(name):
    try:
        place = indicators.resolve_region(name)
    except Exception:
        return None
    return place if place.get("status") == "ok" else None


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
        group.lo == 0 and (birth_ratio or indicator_correction._about_births(parsed))
    ):
        parsed["age_group"] = {"expr": group.expr, "range": group.label(), "basis": group.basis}
        ages = [[group.lo, group.hi]]
        parsed["ages"] = ages
    elif (born := slots.birth_spans(question)) and not indicator_correction._about_births(parsed):
        # 출생을 세는 지표('○○년생이 몇 명 태어났나')는 출생 연도가 곧 조회 연도다:
        # 나이로 돌리지 않는다
        said = [int(y) for y in YEAR.findall(question)]
        parsed["born"] = {"expr": slots.birth_expr(question), "spans": [list(b) for b in born]}
        bands = slots.birth_ages(born, max(said) if said else today.year - 1)
        ages = [list(b) for b in bands] or None
        parsed["ages"] = ages
    elif indicator_correction._generation_read_as_age(question, parsed.get("ages")):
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

    kind = indicator_correction.correct_indicator(
        question, parsed, kind, ages, birth_ratio, undone_pct, today, fix
    )
    kind, mref, by_region_change = scope_correction.correct_scope(
        question, parsed, kind, ages, birth_ratio, birth_ratio_base, today, fix
    )
    period_correction.correct_years(question, parsed, kind, today, by_region_change, fix)
    measure_correction.correct_measures(question, parsed, fix)
    migration_correction.correct_migration(question, parsed, fix)
    period_correction.correct_months(question, parsed, mref, fix)
    if fixes:
        parsed["corrections"] = fixes
    return parsed


_MOVED = {
    "FROM_END": "app.services.qa.corrections.migration_correction",
    "OTHER_END": "app.services.qa.corrections.migration_correction",
    "OTHER_PEOPLE_ASKED": "app.services.qa.corrections.indicator_correction",
    "PEOPLE_PARTICLES": "app.services.qa.corrections.indicator_correction",
    "PEOPLE_WORD": "app.services.qa.corrections.indicator_correction",
    "PEOPLE_YEAR": "app.services.qa.corrections.indicator_correction",
    "PLAIN_PEOPLE_WORD": "app.services.qa.corrections.indicator_correction",
    "RANGE_YEARS": "app.services.qa.corrections.period_correction",
    "RATE_NAME": "app.services.qa.corrections.indicator_correction",
    "REGION_MEAN": "app.services.qa.corrections.measure_correction",
    "SEX_COUNT": "app.services.qa.corrections.measure_correction",
    "SEX_SAID": "app.services.qa.corrections.indicator_correction",
    "SEX_SHARE": "app.services.qa.corrections.measure_correction",
    "SHARE_OF_OTHER": "app.services.qa.corrections.measure_correction",
    "SHARE_WORDS": "app.services.qa.corrections.indicator_correction",
    "SPAN_KINDS": "app.services.qa.corrections.period_correction",
    "TO_END": "app.services.qa.corrections.migration_correction",
    "_about_births": "app.services.qa.corrections.indicator_correction",
    "_age_axis": "app.services.qa.corrections.indicator_correction",
    "_asks_age_share": "app.services.qa.corrections.indicator_correction",
    "_change_rank": "app.services.qa.corrections.measure_correction",
    "_cross": "app.services.qa.corrections.measure_correction",
    "_each_month_end": "app.services.qa.corrections.period_correction",
    "_generation_read_as_age": "app.services.qa.corrections.indicator_correction",
    "_hard_ungrounded": "app.services.qa.corrections.indicator_correction",
    "_keeps_rate_reading": "app.services.qa.corrections.indicator_correction",
    "_last_of_years": "app.services.qa.corrections.period_correction",
    "_mean_of_regions": "app.services.qa.corrections.measure_correction",
    "_movement_one_end": "app.services.qa.corrections.migration_correction",
    "_movement_routes": "app.services.qa.corrections.migration_correction",
    "_narrower_name": "app.services.qa.corrections.indicator_correction",
    "_one_region_years": "app.services.qa.corrections.period_correction",
    "_only_plain_words": "app.services.qa.corrections.indicator_correction",
    "_over_period": "app.services.qa.corrections.period_correction",
    "_plain_people_question": "app.services.qa.corrections.indicator_correction",
    "_plain_token": "app.services.qa.corrections.indicator_correction",
    "_region_mean": "app.services.qa.corrections.measure_correction",
    "_sex_share": "app.services.qa.corrections.measure_correction",
    "_stock_months": "app.services.qa.corrections.period_correction",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
