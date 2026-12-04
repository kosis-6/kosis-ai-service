"""검색용 분류·지역·기간에서 명시 표현과 제외 조건을 보정한다."""

from __future__ import annotations

import re
from typing import Any

from app.services.language import agegroup, timeref
from app.services.retrieval import slots as slots_module
from app.services.retrieval import synonyms
from app.services.retrieval.query import cohort_terms


def correct(question: str, slots: dict[str, Any]) -> dict[str, Any]:
    c = slots["conditions"]
    fixes = []

    def fix(key: str, value: Any, reason: str) -> None:
        if c[key] != value:
            fixes.append({"key": key, "from": c[key], "to": value, "reason": reason})
            c[key] = value

    today = slots_module.date.today()
    spans = cohort_terms.decades(question, today)
    years = sorted(
        {int(y) for y in slots_module.YEAR.findall(question)}
        | cohort_terms.short_years(question)
        | {y for span in spans for y in span}
    )
    slots["time_ref"] = None
    if not years and (
        ref := timeref.recent_period(question, today) or timeref.resolve(question, today)
    ):
        years = [ref.year]
        slots["time_ref"] = {"expr": ref.expr, "year": ref.year, "open_end": ref.open_end}
        fix("year", ref.year, ref.describe(today))
        fix("year_end", None, ref.describe(today))
    else:
        # '2025년 기준 … 입국연도가 2024년인': 2024는 분류 값(항목)이지 조회 기간이 아니다.
        # 다른 연도가 있을 때만 뺀다 (입국연도만 말했으면 그 해를 그대로 둔다)
        observed = [y for y in years if y not in cohort_terms.cohort_years(question)] or years
        fix("year", observed[0] if observed else None, "질문의 연도")
        fix("year_end", observed[-1] if len(observed) > 1 else None, "질문의 기간")
    slots["decades"] = [list(span) for span in spans]
    slots["birth_years"] = sorted(cohort_terms.birth_years(question))
    slots["projection"] = bool(
        slots_module.PROJECTION.search(question) or (years and years[-1] > today.year)
    )
    rule_words = negated_words(question)
    llm_words = [w for w in slots.get("llm_exclude") or [] if llm_excluded_ok(question, w)]
    slots["exclude"] = list(
        dict.fromkeys(rule_words + [w for w in llm_words if not _covered(w, rule_words)])
    )
    if dropped := [w for w in slots.get("llm_exclude") or [] if w not in llm_words]:
        fixes.append(
            {
                "key": "exclude",
                "from": dropped,
                "to": None,
                "reason": "질문에 없거나 빼는 말이 뒤따르지 않음",
            }
        )
    age = agegroup.resolve(question)
    slots["age"] = (
        {"expr": age.expr, "lo": age.lo, "hi": age.hi, "basis": age.basis} if age else None
    )
    ref = c["year_end"] or c["year"] or today.year
    if (
        not age
        and (born := cohort_terms.birth_spans(question))
        and (bands := cohort_terms.birth_ages(born, ref))
    ):
        slots["age"] = {
            "expr": cohort_terms.birth_expr(question),
            "lo": bands[0][0],
            "hi": bands[-1][1],
            "bands": [list(b) for b in bands],
            "basis": f"{ref}년 기준 만 나이",
        }

    if slots_module.HOUSEHOLDER_SEX.search(question) and "가구주 성별" not in c["classes"]:
        c["classes"].append("가구주 성별")
    plain = slots_module.HOUSEHOLDER_SEX.sub("", question)
    slots["spouse"] = spouse_of(question)
    if slots["spouse"]:
        plain = slots_module.FOREIGN_HUSBAND.sub("", slots_module.FOREIGN_WIFE.sub("", plain))
    male, female = bool(slots_module.MALE.search(plain)), bool(slots_module.FEMALE.search(plain))
    if slots_module.SPOUSE_PAIR.search(question):
        fix("sex", None, "결혼한 두 사람 (남편 · 아내)")
    elif slots_module.TOTAL_SEX.search(plain):
        fix("sex", "전체", "남녀 합계 명시")
    elif male != female:
        fix("sex", "남" if male else "여", "한 성별만 언급")
    elif (male and female) or slots_module.BOTH_SEX.search(plain):
        fix("sex", None, "남녀를 나눠 보는 질문")
        if "성별" not in c["classes"]:
            c["classes"].append("성별")
    elif c["sex"] is not None:
        fix("sex", None, "성별 언급 없음")

    region = c["region"]
    if region and region.replace(" ", "") in slots_module.SIDO_ALIAS:
        fix("region", slots_module.SIDO_ALIAS[region.replace(" ", "")], "시도 정식 이름")
    if our_district_misread(question, c["region"]):
        fix("region", None, "'우리 구'의 조사를 지역 이름으로 읽음")
    excluded_regions = {
        slots_module.SIDO_ALIAS.get(w.rstrip("은는을를이가"), w) for w in slots["exclude"]
    }
    if c["region"] and c["region"] in excluded_regions:
        fix("region", None, "빼 달라고 한 지역")

    level = next((lv for lv, pattern in slots_module.LEVEL_WORDS if pattern.search(question)), None)
    if c["region"] and (named := _level_of(c["region"])):
        level = _deeper(level, named)
    if level is None and c["region_level"] is not None:
        fix("region_level", None, "지역 수준 언급 없음")
    elif level is not None:
        fix("region_level", level, "질문의 지역 수준")

    target = slots["target"]
    if target in slots_module.SEX_VALUES:
        slots["target"] = None
        fixes.append({"key": "target", "from": target, "to": None, "reason": "성별은 sex"})
    elif (
        target
        and slots["spouse"]
        and (
            slots_module.FOREIGN_WIFE.search(target) or slots_module.FOREIGN_HUSBAND.search(target)
        )
    ):
        slots["target"] = None
        fixes.append({"key": "target", "from": target, "to": None, "reason": "배우자는 spouse"})
    elif target and slots_module.AGE.search(target):
        slots["target"] = None
        c["items"] = [*c["items"], target]
        fixes.append({"key": "target", "from": target, "to": None, "reason": "연령은 items"})

    analysis: list[str] = []
    for key in ("classes", "items"):
        kept = []
        for v in c[key]:
            if not slots_module.ANALYSIS.search(v):
                kept.append(v)
                continue
            analysis.append(v)
            rest = re.sub(r"\s+", " ", slots_module.ANALYSIS.sub(" ", v)).strip(" 의및와과")
            if rest in ("성별", "성"):
                if "성별" not in c["classes"]:
                    c["classes"] = [*c["classes"], "성별"]
            elif len(re.sub(r"[^가-힣A-Za-z0-9]", "", rest)) >= 2:
                kept.append(rest)
        fix(key, kept, "계산 · 분석 표현은 조건이 아님")
    slots["analysis"] = analysis

    fix(
        "classes",
        [v for v in c["classes"] if not slots_module.REGION_CLASS.fullmatch(v)],
        "지역 분류는 지역 수준",
    )
    fix(
        "items",
        [v for v in c["items"] if v not in slots_module.SEX_VALUES and v != slots["topic"]],
        "성별 값·주제 제외",
    )
    age = agegroup.single_age(question)
    if age and not any(agegroup.span(v) or AGE_VALUE.search(v) for v in c["items"]):
        fix("items", [*c["items"], age], f"질문의 나이 {age}")
    if entry_years := cohort_terms.entry_cohort_years(question):
        fix("classes", list(dict.fromkeys([*c["classes"], "입국연도"])), "질문의 입국연도")
        items = []
        for item in c["items"]:
            if (match := cohort_terms.ENTRY_COHORT_ITEM.fullmatch(item.strip())) and int(
                match[1]
            ) in entry_years:
                item = f"{match[1]}년"
            items.append(item)
        items.extend(f"{year}년" for year in sorted(entry_years))
        fix("items", list(dict.fromkeys(items)), "질문의 입국연도")

    slots["fixes"] = fixes
    return slots


def llm_excluded_ok(question: str, word: str) -> bool:
    w = word.strip()
    if len(w) < 2 or w in slots_module.NEGATION_SKIP:
        return False
    for m in re.finditer(re.escape(w), question):
        if slots_module.NEG_AFTER.search(question[m.end() : m.end() + slots_module.NEG_WINDOW]):
            return True
    return False


def _covered(word: str, words: list[str]) -> bool:
    return any(r.startswith(word) or word.startswith(r) for r in words)


def _strip_link(word: str) -> str:
    m = slots_module.NEG_LINK_TAIL.search(word)
    return word[: m.start()] if m and m.start() >= 2 else word


def negated_words(question: str) -> list[str]:
    words = []
    for m in slots_module.NEGATION.finditer(question):
        phrase = m.group(1).split()
        before = re.findall(r"[가-힣A-Za-z0-9]+|[,·/]", question[: m.start(1)])
        regionish = all(
            _strip_link(w).rstrip("은는을를이가") in slots_module.SIDO_ALIAS for w in phrase
        )
        linked = False
        if phrase and phrase[0] in slots_module.NEG_LINK_WORDS:
            phrase.pop(0)
            linked = True
        if phrase and phrase[0] in slots_module.NEG_CLAUSE_WORDS:
            phrase.pop(0)
            before = []
        while before:
            tok = before.pop()
            if tok in ",·/" or tok in slots_module.NEG_LINK_WORDS:
                linked = True
                continue
            if linked or _strip_link(tok) != tok or (regionish and tok in slots_module.SIDO_ALIAS):
                phrase.insert(0, tok)
                linked = False
                continue
            break
        after = question[m.end() :]
        words += [
            w for w in (_strip_link(w) for w in phrase)
            if w not in slots_module.NEGATION_SKIP and len(w) >= 2
            and (not re.search(r"\d", w) or re.fullmatch(r"\d+인[가-힣]*", w))
            and w.rstrip("은는을를이가") not in after
        ]  # fmt: skip
    return list(dict.fromkeys(words))


def spouse_of(question: str) -> str | None:
    if not slots_module.MARRIAGE.search(question):
        return None
    wife, husband = (
        bool(slots_module.FOREIGN_WIFE.search(question)),
        bool(slots_module.FOREIGN_HUSBAND.search(question)),
    )
    if wife == husband:
        return None
    return "외국인 아내" if wife else "외국인 남편"


AGE_VALUE = re.compile(r"\d+\s*(?:세|살|대)")


OUR_DISTRICT = re.compile(r"우리\s*(구|군)(로|에서|에|는|은|의|가|를|도)?(?![가-힣])")


DISTRICT_TAGS = ("NNG", "NR", "NNB")


def our_district_misread(question: str, region: str | None) -> bool:
    if not region:
        return False
    if synonyms.morph_backend() == "kiwi":
        return _misread_by_morph(question, region)
    return _misread_by_regex(question, region)


def _district_stem(region: str) -> tuple[str, str]:
    plain = region.replace(" ", "")
    base = slots_module._SIDO_HEAD.sub("", plain) or plain
    return base, (base[:-1] if len(base) > 1 and base.endswith(("구", "군")) else base)


def _misread_by_regex(question: str, region: str) -> bool:
    if not (m := OUR_DISTRICT.search(question)):
        return False
    base, stem = _district_stem(region)
    if stem not in (m[1] + (m[2] or ""), m[1]):
        return False
    full = base if base != stem else f"{stem}{m[1]}"
    return full not in question


def _misread_by_morph(question: str, region: str) -> bool:
    toks = synonyms.tokenize(question)
    our = None
    for a, b in zip(toks, toks[1:], strict=False):
        if (a.form, a.tag) == ("우리", "NP") and b.form in ("구", "군") and b.tag in DISTRICT_TAGS:
            our = b
            break
    if our is None:
        return False
    base, stem = _district_stem(region)
    josa = next((t.form for t in toks if t.start == our.end and t.tag.startswith("J")), "")
    if stem not in (our.form, our.form + josa):
        return False
    proper = {t.form for t in toks if t.tag == "NNP"}
    return not ({base, stem, f"{stem}{our.form}"} & proper)


def _level_of(region: str) -> str | None:
    last = region.split()[-1]
    if region in slots_module.SIDO and len(region.split()) == 1:
        return "시도"
    if last.endswith(("읍", "면", "동")):
        return "읍면동"
    if last.endswith(("시", "군", "구")):
        return "시군구"
    return None


def _deeper(a: str | None, b: str) -> str:
    if a is None:
        return b
    return max(a, b, key=slots_module.REGION_LEVELS.index)


def _text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return None if value in ("", "null", "없음") else value


def _texts(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [t for v in value if (t := _text(v))]


def _year(value: Any) -> int | None:
    try:
        year = int(value)
    except (TypeError, ValueError):
        return None
    return year if 1900 <= year <= 2100 else None
