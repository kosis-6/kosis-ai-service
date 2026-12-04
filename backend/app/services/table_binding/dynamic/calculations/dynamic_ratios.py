"""선택한 표의 분자와 분모의 범위를 바탕으로 비율 명세를 만든다."""

from __future__ import annotations

import re

from app.services import qa
from app.services.statistics import indicators, lookup
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_names, dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_answer, dynamic_ratio_values
from app.services.table_binding.dynamic.columns import (
    dynamic_count_axes,
    dynamic_selection,
    dynamic_sexes,
)

SHOWN_ANSWERS = 20


def _answer_cells(
    tbl_id: str, dims: list[dynamic_schema.Dim], region_dim: int | None, settled: set[int]
) -> dict | None:
    """고른 표의 조사 문항 분류(합계 칸 없이 응답마다 비율이 있는 분류)와 그 응답 칸들.
    단위가 다른 칸(사례수 · 평균)은 others로 나눈다. 그런 분류가 하나가 아니거나 질문의 말로
    칸이 정해진 분류면 None"""
    others = [d for d in dims if d.no != region_dim and len(d.codes) > 1]
    open_dims = [d for d in others if not (d.total() or d.default() or d.sex_codes())]
    if len(open_dims) != 1 or open_dims[0].no in settled:
        return None
    d = open_dims[0]
    whole = {o.no: o.total() or o.default() for o in others if o is not d}
    if None in whole.values():
        return None
    item = whole.get(0) or next(iter(dims[0].codes))
    units = {
        code: dynamic_indicator._unit(
            tbl_id, code if d.no == 0 else item, {} if d.no == 0 else {d.no: [code]}
        )[0]
        for code in d.codes
    }
    codes = [c for c, u in units.items() if u == "%"]
    if len(codes) < 2:
        return None
    return {
        "dim": d.no,
        "codes": codes,
        "others": [[c, d.codes[c], u or ""] for c, u in units.items() if u != "%"],
    }


def _parts_spec(
    spec: dict, src: dict, plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim], tbl_nm: str
):
    dim_no, codes, op = plan.multi
    d = plan.multi_dim or next(x for x in dims if x.no == dim_no)
    whole = d.total()
    if op == "sum" and whole and whole not in codes:
        if why := dynamic_indicator.part_within_whole(src, d.col, codes, whole):
            return None, why
    if plan.multi_word and (why := dynamic_ratio_values._leaves_overlap(src, d, tbl_nm)):
        return None, why
    if plan.sex_dim is not None and d is not plan.sex_dim:
        src["by_sex"] = {s: dynamic_count_axes._sex_override(plan, s) for s in ("계", "남", "여")}
    if plan.age_dim is not None and d.no == plan.age_dim.no:
        # 연령대끼리 견준다: 연령 합계 조건이 남으면 칸마다 값이 비어 나온다
        for key in dynamic_answer.AGE_KEYS:
            src.pop(key, None)
    words = [
        dynamic_selection._label_name(x.codes[plan.matched[x.no]])
        for x in dims
        if x.no in plan.matched and x.no != dim_no and plan.matched[x.no] != x.total()
    ]
    # 표의 일부만 세는 칸을 골랐나 (칸이 하나뿐인 분류는 표 전체다)
    narrowed = any(
        len(x.codes) > 1 and plan.matched[x.no] != x.total()
        for x in dims
        if x.no in plan.matched and x.no != dim_no
    )
    subject = " ".join(words) or plan.multi_name or dynamic_ratio_values.table_subject(tbl_nm)
    if plan.multi_word:
        # 한 낱말을 가진 칸들의 합: 그 말이 이름이다 ('개 보유 가구'). 이름이 '가구'뿐이면
        # 무엇을 센 값인지 알 수 없다
        held = "보유" if "보유" in tbl_nm else ""
        subject = " ".join(x for x in (plan.multi_word, held, subject) if x)
    elif (
        not words
        and not plan.multi_name
        and any(dynamic_schema._norm(subject) in dynamic_schema._norm(d.codes[c]) for c in codes)
    ):
        subject = ""
    labels = [d.codes[c] for c in codes]
    if plan.multi_name:
        # 한 값의 남 · 여 칸: 이름은 그 값, 칸은 성별로 ('기대수명은 여자가 남자보다 …')
        labels = [
            "남자" if dynamic_sexes._sex_tail(d.codes[c])[1] == "남" else "여자" for c in codes
        ]
    spec.update(
        name=subject or spec["name"],
        parts_op={"op": op, "col": d.col, "dim": d.name, "codes": codes, "subject": subject,
                  "labels": labels,
                  **({"total": plan.share_total, "counted": _share_subject(plan, dims)}
                     if plan.share_total else {}),
                  **({"whole": True} if not narrowed and not plan.multi_name else {}),
                  **({"word": plan.multi_word} if plan.multi_word else {})},
        fixed={"type": "parts"},
        cells=f"{d.name} {', '.join(d.codes[c] for c in codes[:5])}",
    )  # fmt: skip
    return spec, None


def _share_subject(plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim]) -> str:
    """구성비가 나눈 전체의 이름: 항목을 나눴으면 합계 칸, 분류를 나눴으면 고른 항목"""
    item = next(d for d in dims if d.no == 0)
    code = plan.share_total if plan.multi[0] == 0 else plan.pick[0]
    name = dynamic_selection._label_name(item.codes[code])
    return re.sub(r"\s+가구$", "", name) if name.endswith("가구 가구") else name


def _ratio(spec, src, plan, dims, parsed, tbl_nm="", *, question=""):
    sex = parsed.get("sex") or "계"
    parts = []
    scope = dynamic_schema.WITHIN.split(question, maxsplit=1)
    population_ages = qa.resolved_ages(scope[0]) if len(scope) == 2 else []
    ages = (parsed.get("ages") or [])[:1]
    age_dim = plan.age_dim
    population_label = ""
    if population_ages:
        if age_dim is None:
            return None, "표에 모집단을 제한할 연령 구분이 없음"
        population_ages = dynamic_ratio_values._merged_age_bands(population_ages)
        population_label = "·".join(map(indicators.age_label, population_ages))
        requested_ages = qa.resolved_ages(scope[1])
        ages = dynamic_ratio_values._age_intersection(requested_ages, population_ages)
        if requested_ages and not ages:
            return None, "분자의 연령이 모집단의 연령 범위에 포함되지 않음"
        try:
            population_codes = [
                code for band in population_ages for code in lookup._age_codes(src, band)
            ]
        except lookup.AgeMismatch:
            return None, "모집단의 연령 구간을 표의 연령 칸으로 만들 수 없음"
        if not ages:
            src = dynamic_answer._without_age(src)
            src["filters"] = {**src.get("filters", {}), age_dim.col: population_codes}
    population_sex = False
    if plan.sex_dim is not None and sex in ("남", "여"):
        d = plan.sex_dim
        population_sex = (
            len(scope) == 2
            and bool(qa.GENDER_WORDS[sex].search(scope[0]))
            and not any(pattern.search(scope[1]) for pattern in qa.GENDER_WORDS.values())
        )
        if population_sex:
            override = dynamic_count_axes._sex_override(plan, sex)
            src = {
                **src,
                **override,
                "filters": {**src.get("filters", {}), **override.get("filters", {})},
            }
        else:
            word = "남자" if sex == "남" else "여자"
            parts.append((d.col, [d.sex_codes()[sex]], plan.pick[d.no], word))
    if age_dim is not None and ages:
        try:
            codes = [code for band in ages for code in lookup._age_codes(src, tuple(band))]
        except lookup.AgeMismatch:
            return None, "질문한 연령 구간을 표의 연령 칸으로 만들 수 없음"
        den = population_codes if population_ages else age_dim.total()
        parts.append((age_dim.col, codes, den, "·".join(map(indicators.age_label, ages))))
    said_parts = len(parts)  # 성별 · 연령 말로 만든 분자 (아래는 질문이 고른 칸의 분자)
    for d in dims:
        whole = (
            d.total()
            or dynamic_ratio_values._item_whole(d, tbl_nm)
            or dynamic_ratio_values._measure_item(d, plan, parsed, src)
        )
        if d.no in plan.bands and whole:
            codes, label = plan.bands[d.no]
            parts.append((d.col, list(codes), whole, label))
        elif d.no in plan.matched and whole and plan.matched[d.no] != whole:
            if d is not plan.sex_dim:
                code = plan.matched[d.no]
                if indicators.find_regions(d.codes[code]):
                    continue
                parts.append((d.col, [code], whole, d.codes[code]))
    if len(parts) > 1 and not said_parts and not population_ages and not population_sex:
        return _joint_ratio(spec, src, plan, dims, parts, tbl_nm, question)
    if len(parts) != 1:
        return None, "비율의 분자·분모를 정하지 못함"
    _, num_codes, den_code, _ = parts[0]
    if isinstance(den_code, str) and [den_code] == list(num_codes):
        return None, "비율의 분자와 분모가 같은 칸"
    col, num, den, part = parts[0]
    if why := dynamic_indicator.part_within_whole(src, col, num, den):
        return None, why
    num_src = (
        dynamic_answer._without_age(src) if plan.age_dim and col == plan.age_dim.col else dict(src)
    )
    filters = dict(src.get("filters", {}))
    if col == "item_id":
        num_src["item_id"] = num if len(num) > 1 else num[0]
        num_src["den_item_id"] = den
        num_src["den_filters"] = filters
    else:
        num_src["filters"] = {**filters, col: num if len(num) > 1 else num[0]}
        num_src["den_item_id"] = src["item_id"]
        num_src["den_filters"] = {**filters, col: den}
    if plan.sex_dim is not None and plan.sex_dim.no != 0 and sex == "계" and not population_sex:
        # 성별 '계' 칸을 분자 · 분모 조회에 붙인다. 건수 경로는 by_sex 로 붙지만 비율 경로는 빠지면
        # 계 + 남 + 여가 합산된다 (보이는 분자 · 분모가 2배)
        whole_sex = {plan.sex_dim.col: plan.pick[plan.sex_dim.no]}
        num_src["filters"] = {**whole_sex, **num_src.get("filters", {})}
        num_src["den_filters"] = {**whole_sex, **num_src.get("den_filters", {})}
    whole = next(d.codes for d in dims if d.col == col)
    name = spec["name"]
    if population_label:
        name = f"{population_label} {dynamic_names._without_age_words(name)}"
    if population_sex and not qa.GENDER_WORDS[sex].search(name):
        name = f"{'남성' if sex == '남' else '여성'} {name}"
    whole_label = population_label if age_dim and col == age_dim.col and population_label else None
    whole_name = _whole_name(whole_label, whole, den)
    # '계산: A ÷ B' 줄의 이름 · 단위 (없으면 칸 코드 · '명'이 나온다: 'T2 49,404명 ÷ T1 88,130명')
    num_src.setdefault("num_label", dynamic_selection._label_name(part))
    if whole_name:
        num_src.setdefault("den_label", whole_name)
    if spec.get("unit") and spec["unit"] != "%":
        num_src.setdefault("operand_unit", spec["unit"])
    out = {
        **spec,
        "name": _ratio_name(name, dynamic_selection._label_name(part), whole_name),
        "unit": "%",
        "kind": "ratio",
        "formula": f"{part} ÷ {whole_label or whole.get(den, '합계')} × 100",
        "sources": [num_src],
    }
    if population_ages or (age_dim is not None and col == age_dim.col):
        out["ages_in_filters"] = True
    return out, None


def _joint_ratio(spec, src, plan, dims, parts, tbl_nm, question):
    """질문이 고른 칸이 여러 분류에 걸친 비율: 그 칸들을 함께 만족하는 값 ÷ 그 분류들의 합계.
    '혼인 중 남녀 모두 초혼인 비율' = (남편 초혼 · 아내 초혼) ÷ (남편 총계 · 아내 총계).
    '초혼 남편 중 …'처럼 고른 칸이 모집단('~ 중' 앞)에 있으면 분자 · 분모를 정하지 못한다"""
    cols = [col for col, _, _, _ in parts]
    if len(set(cols)) != len(cols) or any(isinstance(den, list) for _, _, den, _ in parts):
        return None, "비율의 분자·분모를 정하지 못함"
    scope = dynamic_schema.WITHIN.split(question, maxsplit=1)
    if len(scope) == 2 and any(
        dynamic_schema._norm(label) in dynamic_schema._norm(scope[0]) for *_, label in parts
    ):
        return None, "비율의 분자·분모를 정하지 못함"
    for col, num, den, _ in parts:
        if why := dynamic_indicator.part_within_whole(src, col, num, den):
            return None, why
    by_col = {d.col: d for d in dims}
    num_src = dict(src)
    filters = dict(src.get("filters", {}))
    num_filters, den_filters = dict(filters), dict(filters)
    den_item = src["item_id"]
    labels = []
    for col, num, den, label in parts:
        if col == "item_id":
            num_src["item_id"] = num if len(num) > 1 else num[0]
            den_item = den
        else:
            num_filters[col] = num if len(num) > 1 else num[0]
            den_filters[col] = den
        # 분류 이름의 주인을 붙인다 ('남편의 혼인종류별' → '남편 초혼')
        axis = re.sub(r"(별|구분)$", "", by_col[col].name.strip()).split("의 ")[0]
        labels.append(
            f"{axis} {dynamic_selection._label_name(label)}"
            if col != "item_id"
            else dynamic_selection._label_name(label)
        )
    num_src.update(filters=num_filters, den_item_id=den_item, den_filters=den_filters)
    part = " · ".join(labels)
    subject = dynamic_ratio_values.table_subject(tbl_nm)
    whole_name = f"{subject} 전체" if subject else "전체"
    num_src.setdefault("num_label", part)
    num_src.setdefault("den_label", whole_name)
    if spec.get("unit") and spec["unit"] != "%":
        num_src.setdefault("operand_unit", spec["unit"])
    return {
        **spec,
        "name": f"{subject or spec['name']} 중 {part} 비율",
        "unit": "%",
        "kind": "ratio",
        "formula": f"{part} ÷ {whole_name} × 100",
        "sources": [num_src],
    }, None


def _whole_name(whole_label: str | None, whole: dict, den: str | list[str]) -> str:
    """비율 분모의 이름 ('계산: A ÷ B' 줄 · 답 이름). 모집단을 연령으로 좁힌 비율('65세 이상 인구 중
    80세 이상')은 분모가 연령 칸 목록이라 칸 이름이 없다: 그때는 모집단 이름(whole_label)을 쓴다.
    괄호 없이 `whole_label or 칸이름 if 칸 하나 else ""` 로 쓰면 `(whole_label or 칸이름) if …` 로
    읽혀, 분모가 목록이면 whole_label 이 있어도 ""이 되어 계산 줄 분모가 칸 코드로 나왔다 (12/01)"""
    return whole_label or (
        dynamic_selection._label_name(whole.get(den, "")) if isinstance(den, str) else ""
    )


def _ratio_name(name: str, part: str, whole: str = "") -> str:
    if re.search(r"비율|비중|%", name):
        # 이름이 분자를 말하지 않으면 넣는다 ('1인 가구 비율' → '1인 가구 중 70세 이상 비율'):
        # 그대로 두면 1인 가구 전체의 비율로 읽힌다
        core = dynamic_schema._norm(re.sub(r"\(.*?\)", "", part))
        if not core or core in dynamic_schema._norm(name):
            return name
        subject = re.sub(r"\s*(?:의\s*)?(?:비율|비중)$", "", name.strip())
        return f"{subject} 중 {part} 비율" if subject and subject != name.strip() else name
    subject = re.sub(r"\s*수$", "", name)
    # 부분 칸 이름을 빼면 남는 말이 없으면('미성년자녀-없음' 칸 하나를 고름) 합계 칸 이름을 쓴다
    # ('미성년자녀-없음 중 미성년자녀-없음 비율'이 되지 않게)
    # 칸 이름이 여러 낱말이면('가구원 모두 65세이상') 그 낱말들을 뺀다
    part_words = {dynamic_schema._norm(w) for w in part.split()} | {dynamic_schema._norm(part)}
    rest = " ".join(w for w in subject.split() if dynamic_schema._norm(w) not in part_words)
    subject = rest or whole or subject
    return f"{subject} 중 {part} 비율"
