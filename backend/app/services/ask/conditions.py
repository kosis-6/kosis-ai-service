import copy
import re
from typing import Any

from app.services import qa
from app.services.ask import ask_followup
from app.services.language import timeref
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator

TYPES = {"value", "trend", "compare", "rank", "composition"}


NO_CONDITIONS = {"other", "parse_error", None}


SEX_WORDS = re.compile(r"남자|여자|남성|여성|남녀|(?<![구특])성별")

LABELS = {"indicator": "지표", "regions": "지역", "period": "기간", "sex": "성별"}


def has_period(question: str) -> bool:
    return bool(
        ask_followup.has_explicit_year(question)
        or timeref.RECENT_N_YEARS.search(question)
        or timeref.N_YEARS_AGO.search(question)
        or ask_followup.FROM_PAST.search(question)
        or any(word in question for word, _ in timeref.WORDS)
    )


def sources_of(question: str, parsed: dict) -> dict[str, str]:
    return {
        "indicator": "user",
        "regions": "user" if parsed.get("regions") else "default",
        "period": "user" if has_period(question) else "default",
        "sex": "user"
        if parsed.get("sex") not in (None, "계") or SEX_WORDS.search(question)
        else "default",
    }


def _pair_when(pair: list) -> str:
    """묶음 하나의 시점 ('2020년(서울)' · '2020년 3월(서울)')."""
    month = f" {qa._month_label(*pair[2])}" if len(pair) > 2 else ""
    return f"{pair[1]}년{month}({pair[0]})"


def period_text(c: dict) -> str | None:
    start, end = c.get("start_year"), c.get("end_year")
    if c.get("dated_months") and start and end and (months := c.get("months")):
        return f"{start}년 {months[0]}월~{end}년 {months[1]}월"
    if c.get("type") == "trend" and start and end:
        return f"{start}~{end}년" if start != end else f"{start}년"
    if c.get("type") == "trend" and start and not c.get("year"):
        return f"{start}년부터"
    if c.get("type") == "rank" and c.get("change_from") and c.get("year"):
        return f"{c['change_from']}년 → {c['year']}년"
    if len(pairs := c.get("pairs") or []) > 1:
        return " · ".join(_pair_when(p) for p in pairs)
    if c.get("year") and len(months := c.get("months_each") or []) == 1:
        m0, m1 = months[0]
        return f"{c['year']}년 {m0}월" if m0 == m1 else f"{c['year']}년 {m0}~{m1}월"
    return f"{c['year']}년" if c.get("year") else None


def applied(
    conditions: dict, sources: dict[str, str], *, include_regions: bool = True
) -> list[dict[str, str]]:
    if conditions.get("type") in NO_CONDITIONS:
        return []
    regions = conditions.get("regions") or []
    if not regions and conditions.get("type") == "rank":
        regions = [f"{conditions.get('sido') or '전국'} {conditions.get('level') or '시도'}별"]
    values = {
        "indicator": ", ".join(conditions.get("indicators") or [])
        or qa.birth_ratio_label(conditions.get("indicator"), conditions.get("birth_ratio_base")),
        "regions": ", ".join(regions) if include_regions else None,
        "period": period_text(conditions),
        "sex": conditions.get("sex"),
    }
    return [
        {"name": LABELS[key], "value": str(value), "source": sources.get(key, "default")}
        for key, value in values.items()
        if value
    ]


def _clear_period_questions(conditions: dict) -> None:
    asked = {
        k: v
        for k, v in (conditions.get("asked") or {}).items()
        if k in ("survey", "survey_missing", "registered_population", "stage")
    }
    if asked:
        conditions["asked"] = asked
    else:
        conditions.pop("asked", None)


def _clear_dated_months(conditions: dict) -> None:
    if conditions.pop("dated_months", False):
        conditions.pop("months", None)


def effective(parsed: dict, result: dict) -> dict:
    c = {k: v for k, v in parsed.items() if k not in ("corrections", "raw")}
    series = next((r["series"] for r in qa._leaves(result) if r.get("series")), None)
    if result.get("status") == "ok" and series:
        c["start_year"], c["end_year"] = series[0]["year"], series[-1]["year"]
        c["year"] = c["end_year"]
        kept = c.pop("open_end", False) and parsed.get("end_year") == c["end_year"]
        if kept or not parsed.get("end_year"):
            c["open_end"] = True
        _clear_period_questions(c)
    elif result.get("status") == "ok" and result.get("year"):
        c["year"] = result["year"]
        if "ranking" in result:
            c["change_from"] = result.get("change_from")
        if (c.get("asked") or {}).get("latest") and not result.get("as_of"):
            c["asked"] = {**c["asked"], "latest": False}
    if sex_not_split(parsed, result):
        c["sex"] = "계"
    return c


SIDE_IN_NAME = {"남": re.compile(r"남편|남자|남성"), "여": re.compile(r"아내|여자|여성")}


def sex_not_split(parsed: dict, result: dict) -> bool:
    leaves = qa._leaves(result) if result.get("status") == "ok" else []
    spec = parsed.get("dynamic_spec") or {}
    named = SIDE_IN_NAME.get(parsed.get("sex") or "")
    if named and leaves and all(named.search(r.get("indicator") or "") for r in leaves):
        return False
    if spec.get("kind") == "ratio" and (spec.get("fixed") or {}).get("sex") == parsed.get("sex"):
        return False
    return (
        parsed.get("sex") in ("남", "여")
        and bool(leaves)
        and all(r.get("sex") == "계" for r in leaves)
    )


def inherited_notice(
    conditions: dict, sources: dict[str, str], previous: dict | None = None
) -> str | None:
    """앞 질문에서 이어받은 조건을 알린다.

    Args:
        conditions: 최종 조회 조건 (effective). 질문을 읽은 조건이나 LLM이 쓴 문장이 아니다.
        sources: 조건마다의 출처.
        previous: 직전 턴의 최종 조회 조건. 주면 값이 그대로인 조건만 이어받았다고 알린다
            ('2024년'을 이어받았어도 실제로 2025년을 조회했으면 알리지 않는다).
    """
    before = {row["name"]: row["value"] for row in applied(previous, {})} if previous else None
    parts = [
        f"{row['name']} {row['value']}"
        for row in applied(conditions, sources)
        if row["source"] == "inherited"
        and (before is None or before.get(row["name"]) == row["value"])
    ]
    return f"앞 질문의 조건을 이어받았습니다: {', '.join(parts)}" if parts else None


def restate_sources(question: str, previous: dict, current: dict, sources: dict) -> dict[str, str]:
    """재작성한 문장에 채운 조건의 출처를 복원한다.

    계산 조건은 그대로 둔다.
    """
    said = {
        "indicator": bool(indicators.find_in_text(question)),
        "regions": bool(
            indicators.find_regions(question) or indicators.NATIONAL_WORDS.search(question)
        ),
        "period": has_period(question) or bool(timeref.find(question) or qa.months_asked(question)),
        "sex": bool(SEX_WORDS.search(question)),
    }
    before = {row["name"]: row["value"] for row in applied(previous, {})}
    after = {row["name"]: row["value"] for row in applied(current, {})}
    inherited = {
        key: "inherited"
        for key, name in LABELS.items()
        if not said[key]
        and sources.get(key) == "user"
        and name in before
        and before[name] == after.get(name)
    }
    return {**sources, **inherited}


def _names(value: Any) -> list[str]:
    values = value if isinstance(value, list) else [value]
    return [str(v).strip() for v in values if v and str(v).strip()]


def _same_region(a: str, b: str) -> bool:
    """같은 지역인가.

    둘 다 찾으면 지역 코드로 본다: 글자로만 보면 '부산'과 '부산 해운대구'를 같은 곳으로 봐 '부산
    전체도 같이'가 더해지지 않는다. 못 찾으면 글자가 서로 들어 있는지로.
    """
    found = [indicators.resolve_region(x) for x in (a, b)]
    if all(f.get("status") == "ok" and f.get("region_code") for f in found):
        return found[0]["region_code"] == found[1]["region_code"]
    a, b = a.replace(" ", ""), b.replace(" ", "")
    return a in b or b in a


def _year(value: Any) -> int | None:
    try:
        year = int(value)
    except (TypeError, ValueError):
        return None
    return year if 1900 <= year <= 2100 else None


def _without_gender(term: str, sex: str) -> str:
    word = qa.GENDER_WORDS[sex].pattern
    return re.sub(rf"(?<![가-힣])(?:{word})\s*", "", term, count=1).strip()


SEX_ONLY_TERM = re.compile(r"(?:남녀|남자|여자|남성|여성|성별|[\s,·와과및랑])+")


def _without_sex_only_measures(c: dict) -> None:
    """남녀 나눠 보기 답에 남은, 성별 말만으로 된 지표를 버린다.

    질문 분해가 '남자 여자'를 빠진 대상으로 세면 남자인구수 같은 지표가 남는다. 그대로 두면 이어
    묻기가 그 지표를 따로 물어 남녀 나눠 보기를 잃는다.
    """
    measures = c.get("measure_conditions")
    if not (c.get("split_sex") and isinstance(measures, dict)):
        return
    drop = [
        name
        for name, m in measures.items()
        if SEX_ONLY_TERM.fullmatch(name or "") or SEX_ONLY_TERM.fullmatch(m.get("term") or "")
    ]
    if not drop:
        return
    c["measure_conditions"] = {k: v for k, v in measures.items() if k not in drop} or None
    if c.get("indicators"):
        c["indicators"] = [n for n in c["indicators"] if n not in drop] or None


def apply_changes(conditions: dict, changes: dict) -> tuple[dict, set[str]]:
    c = copy.deepcopy(conditions)
    changed: set[str] = set()
    _without_sex_only_measures(c)

    if name := (changes.get("indicator") or "").strip():
        c["indicator"] = indicators.canonical_name(name) or name
        c["term"] = name
        (c.get("asked") or {}).pop("stage", None)
        for key in (
            "ages",
            "age_group",
            "age_note",
            "housing_condition",
            "unsupported",
            "aggregate",
            "by",
            "indicators",
            "measure_conditions",
        ):
            c.pop(key, None)
        if c["indicator"] not in qa.BIRTH_RATIO_OPPOSITE:
            c.pop("birth_ratio_base", None)
        if c.get("type") == "causal" and "type" not in changes:
            c["type"] = "value"
        changed.add("indicator")

    if (
        c.get("indicator") in qa.BIRTH_RATIO_OPPOSITE
        and (base := changes.get("birth_ratio_base")) is not None
    ):
        c["birth_ratio_base"] = base
        changed.add("indicator")

    region = changes.get("regions")
    if isinstance(region, dict) and (names := _names(region.get("value"))):
        current = list(c.get("regions") or [])
        op = region.get("op")
        if op == "add":
            current += [n for n in names if not any(_same_region(n, r) for r in current)]
        elif op == "remove":
            current = [r for r in current if not any(_same_region(n, r) for n in names)]
        else:
            current = names
        c["regions"] = current
        pairs = c.get("pairs") or []
        for key in ("group", "groups", "aggregate", "sub_area", "ungrounded_region", "pairs"):
            c.pop(key, None)
        if share := c.get("region_share"):
            parts = [{"label": name, "members": [name]} for name in current]
            c["region_share"] = {**share, "parts": parts}
        if pairs and op in ("add", "remove"):
            _keep_pairs(c, pairs, current)
        changed.add("regions")

    year, start, end = (_year(changes.get(k)) for k in ("year", "start_year", "end_year"))
    if changes.get("latest") is True:
        c["year"] = c["start_year"] = c["end_year"] = None
        if c.pop("prediction", None) and c.get("type") == "trend":
            c["type"] = "value"
        changed.add("period")
    elif start or end:
        c["start_year"] = start or c.get("start_year") or c.get("year")
        c["end_year"] = end or c.get("end_year") or c.get("year")
        if c["start_year"] and c["end_year"] and c["start_year"] > c["end_year"]:
            c["start_year"], c["end_year"] = c["end_year"], c["start_year"]
        c["year"] = c["end_year"] or c.get("year")
        changed.add("period")
    elif year:
        c["year"], c["start_year"], c["end_year"] = year, None, None
        changed.add("period")
    if (months := changes.get("months_each")) and isinstance(months, list):
        if c.get("dated_months") and not (start or end):
            c["start_year"] = c["end_year"] = None
        _clear_dated_months(c)
        c["months_each"] = [list(m) for m in months]
        c["months"] = None
        changed.add("period")
    if "period" in changed:
        _clear_period_questions(c)
        _clear_dated_months(c)
        c.pop("time_refs", None)
        c.pop("years_said", None)
        c.pop("pairs", None)
    if "indicator" in changed or "regions" in changed:
        for key in ("movement_route", "movement_routes", "movement_reason", "movement_ratio"):
            c.pop(key, None)

    if changes.get("split_sex") is True and (changes.get("type") or c.get("type")) != "composition":
        c["sex"], c["split_sex"] = "계", True
        changed.add("sex")
    elif changes.get("sex") in ("계", "남", "여"):
        old_sex = c.get("sex")
        if changes["sex"] == "계" and old_sex in ("남", "여"):
            term = c.get("term") or c.get("indicator") or ""
            if not dynamic_indicator.PCT_ASK.search(term):
                c["term"] = _without_gender(term, old_sex)
        c["sex"] = changes["sex"]
        c.pop("split_sex", None)
        if c.get("by") == qa.patterns.AGE_SEX and c["sex"] != "계":
            c["by"], c["age_step"] = "age", c.get("age_step") or 5
        changed.add("sex")

    if (bands := changes.get("ages")) and isinstance(bands, list):
        c["ages"] = [list(band) for band in bands]
        if c.get("type") == "composition" and c.get("by") in (None, "age", qa.patterns.AGE_SEX):
            c["type"], c["split_sex"] = "value", c.get("by") == qa.patterns.AGE_SEX
            c["by"] = None
            c.pop("age_step", None)
        for key in ("age_group", "age_note", "born"):
            c.pop(key, None)
        if c.get("indicator"):
            c["term"] = c["indicator"]
        changed.add("ages")

    if changes.get("type") in TYPES:
        c["type"] = changes["type"]
        if c["type"] == "trend" and c.get("aggregate") == "sum" and c.get("group"):
            c["groups"] = [{"label": c["group"], "members": list(c.get("regions") or [])}]
        if changes.get("by") or c.get("by") == qa.patterns.AGE_SEX:
            c["by"] = changes.get("by")
        if c.get("by") != qa.patterns.AGE_SEX:
            c.pop("age_step", None)
        changed.add("view")
    if isinstance(changes.get("top"), int) and 0 < changes["top"] <= 300:
        c["top"] = changes["top"]
        changed.add("view")
    if isinstance(changes.get("ascending"), bool):
        c["ascending"] = changes["ascending"]
        changed.add("view")
    if changes.get("level") in ("시도", "시군구"):
        if changes["level"] != c.get("level"):
            if "within" not in changes:
                c["within"] = None
            if changes["level"] == "시도" and "sido" not in changes:
                c["sido"] = None
        c["level"] = changes["level"]
        changed.add("view")
    if "sido" in changes and (changes["sido"] is None or isinstance(changes["sido"], str)):
        c["sido"] = changes["sido"] or None
        changed.add("view")
    if "within" in changes and (changes["within"] is None or isinstance(changes["within"], str)):
        c["within"] = changes["within"] or None
        changed.add("view")

    if changed and "type" not in changes:
        _retype(c, changed)
    if c.get("type") not in qa.PAIR_KINDS or "view" in changed:
        c.pop("pairs", None)
    if changed and (measures := c.get("measure_conditions")):
        c["measure_conditions"] = {
            name: apply_changes(measure, changes)[0] for name, measure in measures.items()
        }
    return c, changed


def _keep_pairs(c: dict, pairs: list, regions: list[str]) -> None:
    """지역마다 해가 다른 묶음에서 지역을 빼거나 더할 때 해를 맞춘다.

    남은 지역은 제 해를 지키고, 더한 지역에는 묶음의 가장 최근 해를 쓴다.
    """
    latest = max(p[1] for p in pairs)
    kept = [p for p in pairs if any(_same_region(p[0], x) for x in regions)]
    added = [[x, latest] for x in regions if not any(_same_region(x, p[0]) for p in kept)]
    now = kept + added
    if not now:
        return
    c["year"] = max(p[1] for p in now)
    if len({qa.pair_period(p) for p in now}) > 1:
        c["pairs"] = now
    elif len(now[0]) > 2:
        c["months_each"] = [list(now[0][2])]


def _retype(c: dict, changed: set[str]) -> None:
    kind = c.get("type")
    if kind == "composition" or not ({"regions", "period"} & changed):
        return
    if kind == "rank" and "regions" not in changed:
        return
    count = len(c.get("regions") or [])
    span = bool(c.get("start_year") and c.get("end_year") and c["start_year"] != c["end_year"])
    if span:
        c["type"] = "trend"
    elif count > 1:
        c["type"] = "compare"
    elif count == 1:
        c["type"] = "value"
    elif "regions" in changed:
        c["type"] = "rank"
    else:
        c["type"] = "value"


def with_recent(conditions: dict, changed: set[str], n: int) -> tuple[dict, set[str]]:
    """조건을 '자료 마지막 해를 포함한 N개 해' 추이로 (계산 단계가 asked.recent로 표마다 센다)."""
    c = copy.deepcopy(conditions)
    c["asked"] = {**(c.get("asked") or {}), "recent": n}
    c.pop("time_refs", None)
    c.pop("pairs", None)
    _clear_dated_months(c)
    c["start_year"] = c["end_year"] = None
    if c.get("type") in ("value", "compare"):
        c["type"] = "trend"
    if measures := c.get("measure_conditions"):
        c["measure_conditions"] = {
            name: with_recent(measure, set(), n)[0] for name, measure in measures.items()
        }
    return c, changed | {"period"}


def replace_region(conditions: dict, asked: str | None, picked: list[str]) -> dict:
    c = copy.deepcopy(conditions)
    regions = list(c.get("regions") or [])
    at = regions.index(asked) if asked in regions else None
    c["regions"] = picked if at is None else [*regions[:at], *picked, *regions[at + 1 :]]
    return c
