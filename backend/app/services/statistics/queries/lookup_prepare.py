"""조회 대상과 시점을 결정하고 연령대 및 산식 조건을 검사한다."""

from __future__ import annotations

import re

from app.core.stats_db import StatsNotLoadedError, StatsTableMissing
from app.services.calculation import analysis
from app.services.language.josa import josa
from app.services.statistics import indicators as ind_mod
from app.services.statistics import lookup
from app.services.statistics.queries import lookup_cells, lookup_metadata, lookup_monthly


def _not_additive(spec, region):
    """지역끼리 더할 수 없는 지표를 묶음으로 물었다 (합계출산율 · 조출생률 · 평균 연령)"""
    return {
        "status": "not_additive",
        "indicator": spec["name"],
        "region": region.name,
        "reason": f"{josa(spec['name'], '은는')} 지역끼리 더하거나 평균할 수 없는 값입니다.",
    }


def _diff(base, current, spec):
    fn = analysis.point_change if lookup.kind_of(spec) == "ratio" else analysis.change
    return fn(base, current)


def _round(v, spec):
    if v is None:
        return None
    if lookup.kind_of(spec) == "count":
        return int(round(v))
    return round(v, 3 if abs(v) < 10 and lookup.kind_of(spec) == "value" else 2)


def _resolve(spec, names, year):
    sigungu = any(s["level"] == "시군구" for s in spec["sources"])
    regs = []
    for name in names:
        reg = ind_mod.resolve_region(name, year, sigungu=sigungu)
        if reg["status"] != "ok":
            return {**reg, "indicator": spec["name"]}
        if (bad := ind_mod.not_yet_founded(reg, year, spec["name"])) is not None:
            return bad
        regs.append(ind_mod.in_year(reg, year))
    return regs


def _additive(spec, src):
    """이 출처의 칸을 지역끼리 더해도 되는가: 지표가 건수이거나 분자 · 분모 칸으로 계산하는 비율
    (분자 · 분모가 각각 건수라 더한 뒤 나눠도 맞다). 공표된 비율 · 평균 칸은 더하면 안 된다"""
    return spec.get("unit") in OPERAND_UNITS or bool(src.get("den_item_id"))


def _pick(spec, level, y0, y1, sex):
    fits = []
    for s in lookup_metadata._sources_for_sex(spec, sex):
        if s.get("national_only") and level != "전국":
            continue
        if lookup.LEVELS[s["level"]] < lookup.LEVELS[level]:
            continue
        eff = lookup_metadata._effective(s, sex)
        if eff is not None:
            fits.append({**eff, "additive": _additive(spec, eff)})
    if not fits:
        top = max((s["level"] for s in spec["sources"]), key=lookup.LEVELS.get)
        return None, {
            "status": "no_region_level",
            "indicator": spec["name"],
            "reason": f"{josa(spec['name'], '은는')} {top} 단위까지만 자료가 있습니다.",
            "level": top,
        }
    spans = [(s, lookup._years(s)) for s in fits]
    spans = [(s, span) for s, span in spans if None not in span]
    if not spans:
        return None, {
            "status": "missing_data",
            "indicator": spec["name"],
            "reason": f"{josa(spec['name'], '은는')} 이 표에 값이 없습니다.",
        }
    for s, (lo, hi) in spans:
        if lo <= y0 and y1 <= hi:
            return s, None
    lo, hi = min(a for _, (a, _) in spans), max(b for _, (_, b) in spans)
    if lookup_cells.MONTHS.get() is not None and (latest := _latest_month(s for s, _ in spans)):
        # 월을 물었다: 그달이 아직 공표되지 않았으면 연간 범위가 아니라 마지막 달을 알린다
        y, m = divmod(latest, 100)
        return None, {
            "status": "out_of_range",
            "indicator": spec["name"],
            "reason": f"{spec['name']} 월별 자료는 {y}년 {m}월까지 있습니다.",
            "available_years": [lo, hi],
            "latest_month": [y, m],
        }
    out = {
        "status": "out_of_range",
        "indicator": spec["name"],
        "reason": f"{spec['name']} 자료는 {lo}~{hi}년만 있습니다.",
        "available_years": [lo, hi],
    }
    if (
        y0 == y1 > hi
        and lookup.kind_of(spec) == "count"
        and (m := _ytd_month(spec, level, y1, sex))
    ):
        # 연간 자료가 아직 없는 해: 월별 자료가 공표된 달 (대안 답변이 1월~그달 합으로 답한다)
        out["latest_month"] = [y1, m]
    return None, out


def _ytd_month(spec, level, year, sex) -> int | None:
    """그해 월별 자료가 공표된 마지막 달. 그해 월별 값이 없거나 월별 출처가 없으면 None"""
    src = lookup_monthly._pick_monthly(spec, level, sex)
    if src is None:
        return None
    try:
        _, last = lookup_metadata._month_range(src["table"], lookup_metadata._items(src))
    except (StatsTableMissing, StatsNotLoadedError):
        return None  # 월별 표가 적재되지 않음: 연간 범위 안내만
    return last % 100 if last and last // 100 == year else None


def _latest_month(sources) -> int | None:
    """월별 출처들의 마지막 시점 (202609꼴). 월별 행이 없으면 None"""
    found = [
        lookup_metadata._month_range(s["table"], lookup_metadata._items(s))[1] for s in sources
    ]
    return max((v for v in found if v), default=None)


def _level(regs):
    return max((lookup.REGION_LEVEL.get(r["kind"], "시군구") for r in regs), key=lookup.LEVELS.get)


def _ages(src, ages):
    if not ages:
        if src.get("age_default"):
            return list(src["age_default"]), "", []
        if src.get("age_dim") and not src.get("age_total"):
            # 전 연령 칸이 없는 표('연령별 출산율'): 연령 구간을 말해야 한다
            raise lookup.AgeMismatch
        return (([src["age_total"]] if src.get("age_dim") else None), "", [])
    if not src.get("age_dim"):
        raise lookup.AgeMismatch
    band = tuple(ages[0])
    codes = lookup_cells._age_codes(src, band)
    if src.get("age_single") and len(codes) != 1:
        raise lookup.AgeMismatch  # 비율 칸('연령별 출산율')은 연령 칸 여럿을 더할 수 없다
    notes = []
    if src.get("age_total") and codes == [src["age_total"]]:
        age = src["age_min"]
        notes.append(f"표에 {age}세 미만이 없어 {age}세 이상 전체로 계산했습니다")
        return codes, "", notes
    return codes, ind_mod.age_label(band) + " ", notes


def _band_mismatch(spec, src, ages):
    name = spec["name"]
    if not src.get("age_dim"):
        return {
            "status": "unknown_indicator",
            "indicator": name,
            "reason": f"{josa(name, '은는')} 연령으로 나눈 자료가 없습니다.",
        }
    bands = sorted(
        {
            b
            for _, n in lookup._dim_labels(src["table"], src["age_dim"])
            if (b := lookup_metadata.parse_age(n)) and b[0] >= src.get("age_min", 0)
        },
        key=lambda b: b[0],
    )
    if not ages:
        labels = [ind_mod.age_label(b) for b in bands]
        return {
            "status": "band_mismatch",
            "indicator": name,
            "reason": f"{josa(name, '은는')} 연령 구간마다 값이 있어 볼 연령 구간을 말해 "
            "주셔야 합니다.",
            "available_bands": labels,
            "available_band_ranges": [list(b) for b in bands],
            "alternative": f"볼 수 있는 구간: {', '.join(labels)}",
        }
    lo, hi = ages[0]
    top = hi if hi is not None else lo + 10
    near = [b for b in bands if b[0] <= top + 5 and (b[1] is None or b[1] >= lo - 5)]
    labels = [ind_mod.age_label(b) for b in (near or bands)]
    asked = ind_mod.age_label(tuple(ages[0]))
    return {
        "status": "band_mismatch",
        "indicator": name,
        "reason": f"{josa(name, '은는')} 표의 연령 구간이 질문한 {asked} 구간과 맞지 않아 "
        "그 값을 낼 수 없습니다.",
        "available_bands": labels,
        "available_band_ranges": [list(b) for b in bands],
        "alternative": f"대신 볼 수 있는 구간: {', '.join(labels)}",
    }


def _band_mismatch_any(spec, sex, ages):
    for s in spec["sources"]:
        eff = lookup_metadata._effective(s, sex)
        if eff is None or not eff.get("age_dim"):
            continue
        try:
            _ages(eff, ages)
        except lookup.AgeMismatch:
            return _band_mismatch(spec, eff, ages)
        return None
    return None


def _base(spec, src, status="ok", label="", **extra):
    tbl = lookup._table(src["table"])
    name = label + spec["name"] + (f"({src['label']})" if src.get("label") else "")
    notes = [spec["note"]] if spec.get("note") else []
    if src.get("note"):
        notes.append(src["note"])
    if src.get("national_only") and not src.get("years"):
        notes.append("전국 장기 추이 표(지역 구분 없음) 기준입니다")
    out = {
        "status": status,
        "indicator": name,
        "kind": lookup.kind_of(spec),
        "unit": spec["unit"],
        "formula": spec.get("formula") or f"KOSIS 공표 값 ({tbl['tbl_nm']})",
        "source": f"{tbl['org_nm']}, {tbl['tbl_nm']} ({src['table']})",
        "basis": tbl["basis"] or spec.get("survey") or "KOSIS 공표 값",
        "tbl_id": src["table"],
        "url": ind_mod.kosis_url(src["table"]),
        "notes": notes,
    }
    if spec.get("answer_note"):
        out["answer_note"] = spec["answer_note"]
    if survey := spec.get("survey"):
        out["survey"] = survey
    if spec.get("future_after") is not None:
        out["is_projection"] = True
    out.update({k: v for k, v in extra.items() if k != "notes"})
    out["notes"] = out["notes"] + extra.get("notes", [])
    return out


def _prepare(spec, names, y0, y1, sex, ages):
    regs = lookup._resolve(spec, names, y1)
    if isinstance(regs, dict):
        return regs
    src, err = lookup._pick(spec, _level(regs), y0, y1, sex)
    if err:
        if ages and (band := _band_mismatch_any(spec, sex, ages)):
            return band
        return {**err, "region": ", ".join(r["display"] for r in regs)}
    try:
        age_codes, label, notes = _ages(src, ages)
    except lookup.AgeMismatch:
        return _band_mismatch(spec, src, ages)
    notes += [r["note"] for r in regs if r.get("note")]
    return regs, src, age_codes, label, notes


# ---- 공개 함수 -------------------------------------------------------------------
OPERAND_UNITS = {"명", "천명", "건", "가구", "천가구", "세대", "개", "쌍", "호"}


TOTAL_CELLS = {"계", "합계", "총계", "소계", "전체"}


NAME_UNIT = re.compile(r"\s*\(([^()]*)\)\s*$")


# 항목 이름 안의 구분 기호 ('내국인_미혼' · '내국인-미혼'). 숫자 사이('15-64세')는 그대로 둔다
NAME_JOINER = re.compile(r"(?<=\D)[_-](?=\D)")


FORMULA_TAIL = re.compile(r"\s*×\s*[\d,]+\s*$")


def _formula_names(formula):
    """지표 계산식의 분자 · 분모 이름 ('미혼 인구 ÷ 18세 이상 내국인 인구 × 100'
    → '미혼 인구' · '18세 이상 내국인 인구'). 나누기가 하나가 아니면 쓰지 않는다"""
    if not formula or formula.count("÷") != 1:
        return None, None
    num, den = (FORMULA_TAIL.sub("", NAME_UNIT.sub("", p)).strip() for p in formula.split("÷"))
    return (num, den) if num and den else (None, None)


def _cell_names(tbl_id, dim_no, codes):
    known = lookup._codes(tbl_id, dim_no)
    codes = codes if isinstance(codes, list) else [codes]
    return [known[str(c)][1] if str(c) in known else str(c) for c in codes]


def _operand_name(name):
    """표의 항목 이름을 답에 쓸 이름 · 단위로 ('이혼건수 (건)' → '이혼건수' · 건,
    '내국인(18세이상)_계' → '내국인(18세이상)', '총계' → '전체')"""
    unit = None
    if (m := NAME_UNIT.search(name)) and m[1].strip() in OPERAND_UNITS:
        unit, name = m[1].strip(), name[: m.start()]
    words = NAME_JOINER.sub(" ", name).split()
    if len(words) > 1 and words[-1] in TOTAL_CELLS:
        words = words[:-1]
    text = " ".join(words)
    return ("전체" if text in TOTAL_CELLS else text), unit


def _operand_side(src, item_key, filters, other_filters):
    """분자 또는 분모 한쪽의 이름 · 단위. 항목 이름에, 다른 쪽과 다르게 고정한 분류 칸이 있으면
    그 칸 이름을 괄호로 붙인다 (같은 '총인구' 항목을 65세 이상 ÷ 계로 나눈 표). 항목이 합계뿐이면
    칸 이름만 쓴다 ('전체(3아, 4아)' 대신 '3아, 4아')"""
    tbl = src["table"]
    items = [_operand_name(n) for n in _cell_names(tbl, 0, src[item_key])]
    name = " + ".join(n for n, _ in items)
    unit = next((u for _, u in items if u), None)
    narrowed = [
        n
        for col, codes in filters.items()
        if other_filters.get(col) != codes
        for n in _cell_names(tbl, lookup_metadata._dim_no(col), codes)
        if n not in TOTAL_CELLS
    ]
    if not narrowed:
        return name, unit
    return (", ".join(narrowed) if name == "전체" else f"{name}({', '.join(narrowed)})"), unit


def _operands(src, num, den, formula=None):
    """두 칸을 나눈 사전 지표의 분자 · 분모 (qa._body가 "계산: A ÷ B × 100" 줄로 보여 준다).
    이름은 출처의 num_label · den_label → 지표 계산식(formula) → 표의 항목 이름 순으로 정한다.
    단위는 operand_unit, 없으면 항목 이름의 단위('이혼건수 (건)'). 항목 코드('T2 ÷ T1')를 그대로
    보이면 사용자가 무엇을 나눴는지 알 수 없다"""
    num_filters = src.get("filters", {})
    den_filters = src.get("den_filters") or num_filters
    given_unit = src.get("operand_unit")
    written = _formula_names(formula)

    def side(label, item_key, mine, other):
        if label and given_unit:
            return label, given_unit
        try:
            name, unit = _operand_side(src, item_key, mine, other)
        except StatsTableMissing:
            name, unit = str(src.get(item_key)), None
        return label or name, given_unit or unit or "명"

    (num_label, num_unit), (den_label, den_unit) = (
        side(src.get("num_label") or written[0], "item_id", num_filters, den_filters),
        side(src.get("den_label") or written[1], "den_item_id", den_filters, num_filters),
    )
    return [
        {"label": num_label, "value": ind_mod._operand(num), "unit": num_unit},
        {"label": den_label, "value": ind_mod._operand(den), "unit": den_unit},
    ]
