"""한 지역의 수가 더 큰 지역에서 차지하는 비중을 계산한다.

'서울 인구가 전국에서 차지하는 비율', '수도권 인구 중 서울 비중', '시도별 인구 비중' 같은 질문에
쓴다.
"""

import re

from app.services.calculation import analysis, cross_indicator
from app.services.qa import grounding, measures, patterns
from app.services.statistics import indicators, lookup

NATION = {"label": "전국", "members": ["전국"]}
TYPES = ("value", "compare", "trend", "composition", "rank")
CHANGED = re.compile(r"늘|줄|증가|감소|증감|변화율|성장")
SHARE_WORD = re.compile(r"비중|비율|차지|점유|구성비")
OF_WHOLE = re.compile(r"전체\s*(?:인구\s*)?(?:의|에서|중|가운데|대비)")
AGE_RATIOS = {
    "고령인구 비율": [65, None],
    "유소년인구 비율": [0, 14],
    "생산연령인구 비율": [15, 64],
}
NOT_OF_ONE = ("values", "highest", "lowest", "gap", "gap_unit", "ratio", "operands")
DROPPED = ("unsupported", "ungrounded_by", "groups", "aggregate", "by", "age_step")


def read(question: str, parsed: dict, fix) -> None:
    """질문이 지역의 비중을 물었으면 전체와 부분을 읽는다.

    parsed["region_share"]에 base(전체 지역 묶음)와 parts(비중을 볼 묶음들)를 담는다.
    """
    kind = parsed.get("type")
    if kind not in TYPES or not patterns.PCT_ASK.search(question) and not _takes_up(question):
        return
    if CHANGED.search(question) and not SHARE_WORD.search(question):
        return
    if any(parsed.get(k) for k in ("indicators", "cross", "pairs", "movement_route", "split_sex")):
        return
    if (counted := _counted(question, parsed)) is None:
        return
    base, parts = _places(question, kind, parsed)
    if base is None:
        return
    name, ages = counted
    if parsed.get("indicator") != name:
        fix("indicator", name, "지역의 수가 차지하는 비중")
        parsed["term"] = name
    if ages:
        parsed["ages"] = [ages]
    regions = list(dict.fromkeys(m for p in parts for m in p["members"]))
    if (parsed.get("regions") or []) != regions:
        fix("regions", regions, f"'{base['label']}'에서 차지하는 비중")
    want = "rank" if not parts else kind if kind == "trend" else "compare" if parts[1:] else "value"
    if kind != want:
        fix("type", want, "지역이 차지하는 비중을 물음")
    for key in DROPPED:
        parsed.pop(key, None)
    parsed["region_share"] = {"base": base, "parts": parts}
    parsed["group"] = (
        " · ".join(p["label"] for p in parts) if any(_many(p) for p in parts) else None
    )
    parsed["grounded"] = True
    if want != "trend" and not parsed.get("year"):
        parsed.setdefault("asked", {})["latest"] = True


def _takes_up(question: str) -> bool:
    return bool(patterns.SHARE_ASK.search(question))


def _many(unit: dict) -> bool:
    return len(unit["members"]) > 1


def _counted(question: str, parsed: dict) -> tuple[str, list | None] | None:
    """비중을 낼 건수 지표와 연령.

    지표가 그 자체로 비율이면 None.
    """
    name = indicators.canonical_name(parsed.get("indicator") or "")
    if indicators.spec(name or "") is None:
        said = {n for *_, n in indicators.find_in_text(question)}
        if len(said) != 1:
            return None
        name = said.pop()
    counts = {n for *_, n in indicators.find_in_text(question) if _is_count(n)}
    if parsed.get("grounded") is False and not (parsed.get("unsupported") or counts - {"총인구"}):
        return None
    if counts == {"총인구"} and measures.population_modifier(question):
        return None
    if not _is_count(name) and len(own := counts - {"총인구"}) == 1:
        name = own.pop()
    if name in AGE_RATIOS:
        people = name.split()[0]
        of_people = rf"{people}\s*(?:대비|중|가운데|에서)"
        its_ratio = rf"{people}\s*(?:비율|비중|구성비|%)"
        if re.search(its_ratio, question) and not re.search(of_people, question):
            return None
        return "총인구", AGE_RATIOS[name]
    return (name, None) if _is_count(name) else None


def _is_count(name: str | None) -> bool:
    """지역끼리 더해 전체가 되는 건수 지표인가 (순이동은 전국이 0이라 나눌 수 없다)."""
    sp = indicators.spec(name or "")
    return bool(sp and lookup.kind_of(sp) == "count" and sp.get("national", True))


def _places(question: str, kind: str, parsed: dict) -> tuple[dict | None, list[dict]]:
    """전체가 되는 지역과 비중을 볼 지역들을 읽는다.

    Returns:
        (전체, 부분들). 비중을 볼 지역이 없는 '시도별 비중'은 부분이 빈 목록.
    """
    said = grounding.said_groups(question)
    rest = question
    for word, _ in said:
        rest = rest.replace(word, " " * len(word))
    places = [{"label": w.removesuffix(" 인구"), "members": list(m)} for w, m in said]
    for name in indicators.find_regions(rest):
        reg = indicators.resolve_region(name)
        if reg["status"] == "ok" and reg.get("kind") != "전국":
            places.append({"label": name, "members": [name]})
    nationwide = bool(indicators.NATIONAL_WORDS.search(question) or OF_WHOLE.search(question))
    if patterns.BY_REGION.search(question) and kind in ("rank", "composition", "value", "compare"):
        return _by_region(places, parsed)
    for base in places:
        parts = [p for p in places if p is not base]
        if parts and all(_inside(p, base) for p in parts) and _whole_of(question, base, parts):
            return base, parts
    if not places:
        return None, []
    if nationwide or len(places) > 1 and _covers_nation(places):
        outer = [p for p in places if not any(_inside(o, p) for o in places if o is not p)]
        if patterns.SUM_WORDS.search(question) and len(outer) > 1:
            members = [m for p in outer for m in p["members"]]
            outer = [{"label": " + ".join(p["label"] for p in outer), "members": members}]
        return NATION, outer
    return None, []


def _by_region(places: list[dict], parsed: dict) -> tuple[dict | None, list[dict]]:
    """지역 단위로 물은 비중의 기준 지역과 대상 지역을 정한다.

    '시도별 인구 비중'은 전국에서, '서울 구별 인구 비중'은 서울에서 차지하는 비중이다. 성별이나
    연령을 나눈 비율은 다루지 않는다.
    """
    if parsed.get("sex") in ("남", "여") or parsed.get("ages") or parsed.get("age_group"):
        return None, []
    if parsed.get("type") not in ("rank", "composition") or len(places) > 1:
        return None, []
    return (places[0] if places else NATION), []


def _codes(unit: dict) -> list[dict]:
    return [indicators.resolve_region(m) for m in unit["members"]]


def _inside(part: dict, base: dict) -> bool:
    """part의 지역이 모두 base 안에 있다 (같은 곳은 아니다)."""
    outer = {r.get("region_code") for r in _codes(base)}
    inner = _codes(part)
    if {r.get("region_code") for r in inner} == outer:
        return False
    return all(r.get("region_code") in outer or r.get("sido_code") in outer for r in inner)


def _whole_of(question: str, base: dict, parts: list[dict]) -> bool:
    """base를 전체로 말했나: '서울 인구 중 …', '서울에서 차지하는'.

    '서울 강남구의'는 꾸미는 말.
    """
    others = "|".join(re.escape(p["label"]) for p in parts)
    gap = rf"(?:(?!{others})[가-힣\s]){{0,14}}?"
    return bool(
        re.search(
            rf"{re.escape(base['label'])}(?:시|도|특별시|광역시)?{gap}"
            r"(?:중|가운데|에서|대비|전체|의\s*몇)",
            question,
        )
    )


def _covers_nation(places: list[dict]) -> bool:
    """함께 든 묶음이 전국을 나눈 것인가 ('수도권과 비수도권 인구 비율')."""
    codes = [r.get("region_code") for p in places for r in _codes(p)]
    groups = patterns.REGION_GROUPS
    every = _codes({"members": [*groups["수도권"], *groups["비수도권"]]})
    return sorted(codes) == sorted(r.get("region_code") for r in every)


def compute(q: dict, run) -> dict | None:
    """지역의 값 ÷ 전체 지역의 값 × 100.

    두 값은 같은 지표를 같은 조건으로 낸다. 값 · 추이 하나씩이 아닌 결과(남녀로 나뉨 등)면 None.
    """
    share, kind = q["region_share"], q.get("type")
    base, parts = share["base"], share["parts"]
    plain = {**q, "region_share": None, "group": None, "groups": None, "aggregate": None}

    def one(unit, extra):
        at = {**plain, **extra, "regions": unit["members"], "top": None}
        at["type"] = "trend" if kind == "trend" else "value"
        if _many(unit):
            at["group"] = unit["label"]
            at.update({"groups": [unit]} if kind == "trend" else {"aggregate": "sum"})
        return run(at)

    def every(extra):
        whole = one(base, extra)
        if kind == "rank":
            return [whole, run({**plain, **extra, "regions": [], "top": None, **_level(base)})]
        return [whole, *(one(p, extra) for p in parts)]

    found = every({})
    if bad := next((r for r in found if r.get("status") != "ok"), None):
        return bad
    if any("split" in r for r in found):
        return None
    if kind != "trend" and len({(r.get("year"), r.get("as_of")) for r in found}) > 1:
        year = min(min(r["year"] for r in found), indicators._data_years()[1])
        found = every({"year": year, "asked": {**(q.get("asked") or {}), "latest": False}})
        if bad := next((r for r in found if r.get("status") != "ok"), None):
            return bad
    whole, *inner = found
    if kind == "trend":
        shares = [_trend(whole, r) for r in inner]
        if None in shares:
            return None
        if len(shares) == 1:
            return shares[0]
        head = {k: shares[0][k] for k in ("source", "basis", "tbl_id", "url") if k in shares[0]}
        return {**head, "status": "ok", "split": shares, "split_by": "region"}
    if not whole.get("value"):
        return None
    if kind == "rank":
        rows = [x for x in inner[0].get("ranking") or [] if x.get("value") is not None]
        raw = {x["region"]: analysis.share(x["value"], whole["value"]) for x in rows}
        vals = [{"region": r, "value": round(v, 2)} for r, v in raw.items()]
        out = {**_shell(whole, inner[0]), "year": whole.get("year"), "sex": whole.get("sex")}
        return {**out, **cross_indicator._rank_facts(vals, inner[0], q, raw=raw)}
    return _divided(whole, inner)


def _divided(whole: dict, inner: list[dict]) -> dict | None:
    if not whole.get("value") or any(r.get("value") is None for r in inner):
        return None
    raw = {r["region"]: analysis.share(r["value"], whole["value"]) for r in inner}
    out = {**_shell(whole, *inner), "year": whole.get("year"), "sex": whole.get("sex")}
    if len(inner) > 1:
        vals = [{"region": r, "value": round(v, 2)} for r, v in raw.items()]
        return {**out, **cross_indicator._compare_facts(vals, "%", raw=raw)}
    (part,), name = inner, whole["indicator"]
    out.update(region=part["region"], value=round(raw[part["region"]], 2))
    out["operands"] = [
        {
            "label": f"{r['region']} {name}",
            "value": r["value"],
            "unit": r.get("unit") or "명",
            "tbl_id": r.get("tbl_id"),
        }
        for r in (part, whole)
    ]
    return out


def as_count(question: str, parsed: dict) -> tuple[str, dict, dict] | None:
    """사전에 없는 대상의 비중을 통계표에서 찾을 수를 묻는 질문으로 바꾼다.

    Returns:
        수를 묻는 질문, 그 조건, 기준 지역과 대상 지역. 바꿀 수 없으면 None.
    """
    if not patterns.PCT_ASK.search(question) and not _takes_up(question):
        return None
    if CHANGED.search(question) and not SHARE_WORD.search(question):
        return None
    if parsed.get("type") not in ("value", "compare", "composition"):
        return None
    if (subject := _subject(question, parsed)) is None:
        return None
    base, parts = _places(question, parsed["type"], parsed)
    if base is None or not parts:
        return None
    regions = list(dict.fromkeys(m for unit in [*parts, base] for m in unit["members"]))
    when = f"{parsed['year']}년 " if parsed.get("year") else ""
    counted = {k: v for k, v in parsed.items() if k not in (*DROPPED, "gate_reasons", "cross")}
    counted.update(type="compare", indicator=subject, term=subject, regions=regions, grounded=False)
    asked = f"{when}{', '.join(regions)} {subject} 비교"
    return asked, counted, {"base": base, "parts": parts}


def _subject(question: str, parsed: dict) -> str | None:
    """비중을 물은 대상의 이름.

    질문에 있는 말이어야 한다.
    """
    said = re.sub(r"\s", "", question)
    word = measures.population_modifier(question)
    for name in (parsed.get("term"), parsed.get("indicator"), word and f"{word} 인구"):
        name = re.sub(r"\s*(?:의\s*)?(?:비율|비중|구성비)$", "", name or "").strip()
        if name and not indicators.canonical_name(name) and re.sub(r"\s", "", name) in said:
            return name
    return None


def of_values(result: dict, share: dict) -> dict | None:
    """지역마다의 수로 낸 비중.

    한 지역이라도 값이 없으면 None.
    """
    values = {v["region"]: v["value"] for v in result.get("values") or []}
    if result.get("status") != "ok" or result.get("kind", "count") != "count":
        return None

    def total(unit):
        names = [indicators.resolve_region(m).get("display") or m for m in unit["members"]]
        got = [values.get(n) for n in names]
        shown = unit["label"] if _many(unit) else names[0]
        left = {k: v for k, v in result.items() if k not in NOT_OF_ONE}
        return {**left, "region": shown, "value": None if None in got else sum(got)}

    return _divided(total(share["base"]), [total(p) for p in share["parts"]])


def _level(base: dict) -> dict:
    """시도별 순위인지, 한 시도 안의 시군구 순위인지 정한다."""
    if base is NATION or base["label"] == "전국":
        return {"type": "rank", "level": "시도", "sido": None}
    return {"type": "rank", "level": "시군구", "sido": _codes(base)[0].get("region_name")}


def _shell(whole: dict, *inner: dict) -> dict:
    name = whole["indicator"]
    base = whole["region"]
    keys = ("source", "basis", "tbl_id", "url", "as_of", "extra_sources", "survey")
    notes = [n for r in inner for n in r.get("notes") or [] if n.endswith("의 합계")]
    notes += whole.get("notes") or []
    return {
        "status": "ok",
        "indicator": f"{base} {name} 대비 비중",
        "kind": "ratio",
        "unit": "%",
        "formula": f"지역의 {name} ÷ {base} {name} × 100",
        **{k: whole[k] for k in keys if whole.get(k)},
        "notes": list(dict.fromkeys(notes)),
    }


def _trend(whole: dict, part: dict) -> dict | None:
    total = {(x["year"], x.get("as_of")): x["value"] for x in whole.get("series") or []}
    rows, raw = [], []
    for x in part.get("series") or []:
        of = total.get((x["year"], x.get("as_of")))
        if x.get("value") is None or not of:
            continue
        raw.append(analysis.share(x["value"], of))
        row = {"year": x["year"], "value": round(raw[-1], 2)}
        rows.append({**row, "as_of": x["as_of"]} if x.get("as_of") else row)
    if len(rows) < 2:
        return None
    diff = analysis.point_change(raw[0], raw[-1])
    change = {
        "from_year": rows[0]["year"],
        "to_year": rows[-1]["year"],
        "diff": round(diff, 2),
        "diff_unit": "%p",
    }
    if raw[0]:
        change["relative_rate"] = round(analysis.growth_rate(raw[0], raw[-1]), 1)
    out = _shell(whole, part)
    return {**out, "region": part["region"], "sex": part["sex"], "series": rows, "change": change}
