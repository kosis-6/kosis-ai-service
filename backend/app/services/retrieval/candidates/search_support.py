from __future__ import annotations

import re
from datetime import date
from typing import Any

from app.services import search_rules
from app.services.language import agegroup
from app.services.retrieval import search
from app.services.retrieval import slots as slot_parser
from app.services.retrieval.candidates import search_catalog, search_ranking, search_terms
from app.services.statistics import indicators
from app.services.table_binding import band

CLASS_SAID = {
    "연령": re.compile(r"나이|연령|살|세|\d+\s*대|어린|노인|청년|청소년|고령|아동|유아|미성년"),
    "성별": re.compile(r"남|여|성별"),
    "교육정도": re.compile(r"학력|교육|졸업|학교|대학|대졸|고졸|나온"),
}


def ground_conditions(slots: dict[str, Any]) -> dict[str, Any]:
    c = slots.get("conditions") or {}
    if not search_rules.on("ground_conditions"):
        return slots
    if not (c.get("classes") or c.get("items")):
        return slots
    question = slots.get("question") or ""
    said = search_terms.norm(question)
    text = search_terms.norm(search_terms.keyword_query(slots))

    age_said = bool(CLASS_SAID["연령"].search(question)) or agegroup.span(question) is not None
    entry_years = slot_parser.entry_cohort_years(question)

    def seen(w: str) -> bool:
        return w in said or w in text or search_terms.stem(w) in said

    def grounded(word: str, kind: str) -> bool:
        key = search_terms.norm(word).removesuffix("별")
        if not key:
            return False
        if seen(key):
            return True
        parts = [search_terms.norm(w).removesuffix("별") for w in re.split(r"[\s·/,_]+", word)]
        parts = [w for w in parts if len(w) >= 2]
        if len(parts) > 1 and all(seen(w) for w in parts):
            return True
        if kind == "class":
            if key == "입국연도" and entry_years:
                return True
            axis = next(
                (
                    a
                    for k in (search_terms.norm(word), key)
                    if (a := search.CLASS_ALIAS.get(k, k)) in CLASS_SAID
                ),
                key,
            )
            if axis == "연령" and age_said:
                return True
            if (pat := CLASS_SAID.get(axis)) and pat.search(question):
                return True
        return age_said and (
            agegroup.span(word) is not None or bool(re.search(r"\d+\s*(세|살|대)", word))
        )

    dropped = []
    for kind, field in (("class", "classes"), ("item", "items")):
        keep = []
        for w in c.get(field) or []:
            (keep if grounded(w, kind) else dropped).append(w)
        c[field] = keep
    if dropped:
        slots["dropped_conditions"] = dropped
    return slots


TARGET_MIN = 3


def ground_target(slots: dict[str, Any], tables: list[dict[str, Any]]) -> dict[str, Any]:
    """조건 뽑기가 놓친 통계표 묶음의 대상 이름을 질문에서 채운다.

    대상이 비면 그 대상을 담지 않은 표도 조건에 맞는 표가 된다. '기타 외국인 남자 수'에 외국인
    전체를 센 표가 맞는 경우다.
    """
    if slots.get("target") or slots.get("exclude"):
        return slots
    names = {t["target"] for t in tables if t.get("target")} - {"전체"}
    names = {n for n in names if len(search_terms.norm(n)) >= TARGET_MIN}
    found = search_terms.mentioned_whole(
        sorted(names), search_terms.norm(slots.get("question") or "")
    )
    found = [n for n in found if not indicators.find_regions(n)]
    said = {search_terms.norm(w) for w in (slots.get("conditions") or {}).get("items") or []}
    if len(found) == 1 and search_terms.norm(found[0]) not in said:
        slots["target"] = found[0]
    return slots


def check(t: dict[str, Any], slots: dict[str, Any]) -> dict[str, bool]:
    c = slots["conditions"]
    out: dict[str, bool] = {}
    if c["year"] is not None:
        last = c["year_end"] or c["year"]
        if (ref := slots.get("time_ref")) and ref.get("open_end") and c["year_end"] is None:
            last = date.today().year
        out["year"] = t["start_year"] <= c["year"] and last <= t["end_year"]
        if not out["year"] and slots.get("time_ref") and last > t["end_year"]:
            out["year"] = (
                t["start_year"] <= c["year"] and last - t["end_year"] <= search.PUBLISH_LAG
            )
        if (
            not out["year"]
            and (ref := slots.get("time_ref"))
            and ref.get("open_end")
            and c["year_end"] is None
            and t.get("end_year") is not None
            and t["end_year"] >= (t.get("family_last_year") or t["end_year"])
            and date.today().year - t["end_year"] <= search.CENSUS_CYCLE + search.PUBLISH_LAG
        ):
            out["year"] = True
            out["period"] = t["start_year"] <= c["year"] <= t["end_year"]
    if c["region_level"]:
        levels = set(t["region_levels"])
        if search_rules.on("check_special") and search.MIGRATION.search(slots["topic"]):
            levels |= set(t["prev_region_levels"])
        out["region_level"] = c["region_level"] in levels
        if not out["region_level"] and c.get("region"):
            short = search_terms.norm(search.REGION_SHORT.get(c["region"], c["region"]))
            out["region_level"] = bool(short) and (
                short in t["name_n"]
                or short in search_terms.norm(t["survey_name"])
                or short in t["path_n"]
            )
    sex = c["sex"]
    if sex in ("남", "여"):
        own = "male_only" if sex == "남" else "female_only"
        out["sex"] = (
            t["sex_coverage"] in ("both", own)
            or t["sex"] == sex
            or (
                search_rules.on("check_special")
                and sex == "여"
                and bool(search.FEMALE_ONLY_TABLE.search(t["name_n"]))
            )
            or search_terms.has_value(t, "남자" if sex == "남" else "여자")
            or bool(t.get("male_value" if sex == "남" else "female_value"))
        )
    elif sex == "전체" and t["sex_coverage"] != "none":
        out["sex"] = t["has_total"] is not False
    for cls in c["classes"]:
        if cls == "성별":
            ok = t["sex_coverage"] == "both" or bool(t.get("sex_tables"))
        elif cls == "가구주 성별":
            ok = any("가구주" in n and "성" in n for n in t["class_n"])
        else:
            key = search.CLASS_ALIAS.get(
                search_terms.norm(cls).removesuffix("별"), search_terms.norm(cls).removesuffix("별")
            )
            ok = (
                any(key in n for n in t["class_n"])
                or key in t["name_n"]
                or search_terms.has_value(t, key)
            )
            if key == "미성년자녀유무" and not ok and search_rules.on("check_special"):
                ok = search_terms.has_value(t, "미성년자녀없음") or (
                    any("미성년자녀수" in n for n in [t["name_n"], *t["class_n"]])
                    and (0, 0) in search_terms._child_count_values(t)
                )
            if key == "연령" and not ok:
                ok = any("각세" in n for n in t["class_n"]) or "각세" in t["name_n"]
            if key == "연령" and ok and not search_terms.has_age_axis(t):
                ok = False
        if cls == "성별" and not ok:
            ok = (search_terms.has_value(t, "남자") and search_terms.has_value(t, "여자")) or bool(
                t.get("male_value") and t.get("female_value")
            )
        out[f"class:{cls}"] = ok
    question = slots.get("question") or ""
    child_counts = agegroup.child_counts(question)
    checked_child_items = set()
    for item in c["items"]:
        key = search_terms.norm(item)
        if len(child_counts) == 1 and child_counts == agegroup.child_counts(item, child_axis=True):
            checked = f"item:{item}"
            out[checked] = child_counts <= search_terms._child_count_values(t)
            checked_child_items.add(checked)
            continue
        if counted := agegroup.count_words(item, question):
            ok = all(
                w in t["name_n"]
                or search_terms.has_value(t, w)
                or search_terms.stem(w) in t.get("words", ())
                for w in counted
            )
        elif agegroup.count_digits(item).strip().isdigit():
            ok = False
        else:
            ok = search_terms.has_value(t, key) or key in t["name_n"]
        if not ok and not counted:
            ok = search_terms.stem(key) in t.get("words", ())
        if not ok and (y := search.YEAR_ITEM.match(key)):
            ok = search_catalog.has_year_value(t, y[1])
        if not ok and search_rules.on("defined_axes") and (axes := band.defined_axes([item])):
            ok = any(search_terms.norm(a) in n for a in axes for n in (t["name_n"], *t["class_n"]))
        if not ok and (a := agegroup.span(item)) and t["age_cov"] is not None:
            lo, hi = t["age_cov"]
            rest = search_terms.norm(item.replace(a.expr, " "))
            for w in ("인구", "이상", "층"):
                rest = rest.replace(w, "")
            rest_ok = (
                not rest
                or rest in t["name_n"]
                or search_terms.has_value(t, rest)
                or search_terms.stem(rest) in t.get("words", ())
            )
            ok = rest_ok and lo <= a.lo and (hi is None or (a.hi is not None and a.hi <= hi))
        out[f"item:{item}"] = ok
    if len(child_counts) == 1 and not checked_child_items:
        out["item:자녀 수"] = child_counts <= search_terms._child_count_values(t)
        checked_child_items.add("item:자녀 수")
    if (age := slots.get("age")) and t["age_cov"] is not None:
        lo, hi = t["age_cov"]
        out["age"] = lo <= age["lo"] and (hi is None or (age["hi"] is not None and age["hi"] <= hi))
    if slots.get("projection"):
        out["projection"] = bool(search.PROJECTION_TABLE.search(t["survey_name"] + t["name_n"]))
    if slots.get("spouse"):
        key = search_terms.norm(slots["spouse"])
        out["spouse"] = key in t["name_n"] or search_terms.has_value(t, key)
    if slots.get("exclude"):
        out["exclude"] = not any(
            search_terms._found(search_terms.variants(w), t["name_n"]) for w in slots["exclude"]
        )  # fmt: skip
    if slots.get("target") and slots["target"] != "전체":
        key = search_terms.norm(slots["target"])
        out["target"] = (
            key in t["name_n"]
            or search_terms.has_value(t, key)
            or key in search_terms.norm(t["target"] or "")
            or key in t["path_n"]
        )
    for k, ok in out.items():
        kind, _, word = k.partition(":")
        if (
            not ok
            and k not in checked_child_items
            and kind in ("item", "class")
            and search_rules.on("dictionary")
            and search_ranking.by_dictionary(t, word)
        ):
            out[k] = True
    return out
