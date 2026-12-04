"""선택된 칸으로 통계 조회 명세와 연산 조건을 구성한다."""

from __future__ import annotations

import re

from app.services.retrieval import search
from app.services.statistics import indicators, lookup
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_names, dynamic_periods, dynamic_schema
from app.services.table_binding.dynamic.calculations import (
    dynamic_answer,
    dynamic_ratio_values,
    dynamic_ratios,
)
from app.services.table_binding.dynamic.columns import dynamic_count_axes, dynamic_labels


def _total_plus_others(
    plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim], region_dim: int | None, tbl_id: str
) -> str | None:
    """합계 칸 + 그 분류의 다른 칸('계' + '자녀')을 더해도 되는가. 모든 지역 · 연도에서
    - 계 = 남 + 여: 다른 칸은 계 밖이다 → 계 + 다른 칸을 더한다
    - 계 = 남 + 여 + 다른 칸: 계가 이미 다 담았다 → 계 하나
    둘 다 아니면 더하지 않는다 (이유를 돌려준다)"""
    no, codes, _ = plan.multi
    d = plan.multi_dim or next(x for x in dims if x.no == no)
    total, others = codes[0], codes[1:]
    sexes = sorted(set(d.sex_codes().values()))
    item = plan.pick.get(0) if no != 0 else None
    fixed = {
        k: v for k, v in dynamic_count_axes._filters(plan, dims, region_dim).items() if k != d.col
    }
    try:
        apart = dynamic_indicator._part_rows(tbl_id, d.col, sexes, total, fixed, item)
        inside = dynamic_indicator._part_rows(tbl_id, d.col, [*sexes, *others], total, fixed, item)
    except Exception:
        dynamic_schema.logger.exception("합계 칸과 다른 칸을 더해도 되는지 확인 실패: %s", tbl_id)
        return f"{d.name}의 칸을 더해도 되는지 확인하지 못함"

    def same(rows) -> bool:
        pairs = [(n, t) for n, t, *_ in rows if n is not None and t is not None]
        return bool(pairs) and all(abs(n - t) <= max(0.5, abs(t) * 1e-6) for n, t in pairs)

    if same(apart):
        return None
    if same(inside):
        # 계가 이미 다 담았다: 계를 이루는 칸들의 합으로 보인다 (남자 + 여자 + 자녀 = 계)
        male, female = d.sex_codes()["남"], d.sex_codes()["여"]
        plan.multi = (no, [male, female, *others], "sum")
        plan.with_total = False
        return None
    return f"{d.name}의 {', '.join(d.codes[c] for c in others)} 칸이 합계에 들었는지 알 수 없음"


def _unasked_subset(question: str, tbl_nm: str) -> str | None:
    """표가 세는 대상(이름 끝 · 괄호)을 좁힌 말(쌍태아 · 초혼 · 재혼 · 북한이탈)을 질문이 하지
    않았으면 그 말. 그 표의 값은 질문한 대상 전체가 아니다 ('둘째 이상 출생' ≠ '출생(쌍태아 이상)').
    분류 이름의 말('초혼연령별 기혼자'의 '초혼')은 대상을 좁힌 것이 아니라 보지 않는다.
    '발생기준'은 대상이 아니라 집계 기준이라 보지 않는다"""
    name = dynamic_schema._norm(
        " ".join(
            [dynamic_ratio_values.table_subject(tbl_nm), *re.findall(r"\(([^()]*)\)", tbl_nm or "")]
        )
    )
    for word, asked in search.SUBSET_MODIFIERS.items():
        if word != "발생기준" and word in name and not asked.search(question):
            return word
    return None


def other_population(question: str, tbl_id: str) -> str | None:
    """질문의 지표가 집계 대상을 조사로 정해 두었는데 ('외국인주민 수' = 외국인주민현황) 표가 다른
    조사면 그 이유"""
    population = indicators.population_spec(question)
    survey = dynamic_schema._norm(indicators._survey_of(tbl_id) or "") if population else ""
    if population and survey != dynamic_schema._norm(population["population_survey"]):
        return f"'{population['name']}'의 집계 대상과 다른 조사"
    return None


JOINED_NAMES = re.compile(r"([가-힣]{2,})[·ㆍ]([가-힣]{2,})")


def one_of_joined(question: str, name: str) -> tuple[str, str] | None:
    """둘을 합친 이름('통근·통학 인구')에서 질문이 하나만 말했으면 (말한 것, 합친 이름)"""
    asked = dynamic_schema._norm(question)
    for pair in JOINED_NAMES.findall(name):
        # '통근·통학지' · '통근·통학함'의 끝 글자는 '통학'을 말한 질문과 견줄 때 뗀다
        said = [
            x
            for w in pair
            if (x := next((v for v in (w, w[:-1]) if len(v) > 1 and v in asked), None))
        ]
        if len(said) == 1:
            return said[0], "·".join(pair)
    return None


def _joined_total(
    question: str, plan: dynamic_schema.Plan, dims: list[dynamic_schema.Dim], region_dim: int | None
) -> str | None:
    """둘을 합친 합계 칸('통근·통학 인구-계')인데 질문은 그중 하나만('통근 인구') 말했으면 그 이유.
    다른 분류에서 그 하나의 칸을 골랐으면('통근·통학여부별 통근') 합계로 세지 않은 값이다"""
    cells = [d.codes[c] for d in dims if d.no != region_dim and (c := plan.pick.get(d.no))]
    for name in cells:
        found = one_of_joined(question, name) if dynamic_schema._norm(name).endswith("계") else None
        if found and not any(found[0] in n for n in cells if n != name):
            return f"질문은 '{found[0]}'만 물었는데 둘을 합친 '{found[1]}' 칸"
    return None


def _one_of_joined(name: str) -> str:
    """둘을 합친 이름에서 고른 하나만 남긴다
    ('통근·통학 인구(12세 이상) 통근 수' → '통근 인구(12세 이상) 수',
    '통근함 통근·통학 인구' → '통근 인구', '통근·통학함 통근·통학 인구' → '통근·통학 인구')"""
    words = name.split()
    for i, word in enumerate(words):
        pair = JOINED_NAMES.match(word)
        for k, other in enumerate(words) if pair else []:
            one = other.removesuffix("함")
            if k != i and one in (*pair.groups(), pair[0]):
                words[i] = word.replace(pair[0], one, 1)
                return " ".join(w for n, w in enumerate(words) if n != k)
    return name


def _says_table(question: str, tbl_nm: str) -> bool:
    """질문이 표 이름의 낱말을 모두 말했는가. 낱말 하나짜리 이름('연령')은 표를 말한 것이 아니다"""
    words = [w for w in map(dynamic_schema._norm, tbl_nm.split()) if w]
    return len(words) >= 2 and all(w in dynamic_schema._norm(question) for w in words)


def build_source(tbl_id, level, plan, dims, region_dim, excluded_axes):
    item: str | list[str] = plan.pick[0]
    if 0 in plan.bands and region_dim != 0:
        item = list(plan.bands[0][0])  # 항목 축의 구간 ('35-39세' · '40-44세'): lookup 이 더한다
    src = {"table": tbl_id, "level": level, "item_id": item}
    if excluded_axes:
        src["complete_dims"] = sorted(excluded_axes)
    if level == "전국":
        src["national_only"] = True
    filters = dynamic_count_axes._filters(plan, dims, region_dim)
    if plan.sex_dim is not None:
        filters.pop(plan.sex_dim.col, None)
    if filters:
        src["filters"] = filters
    if plan.age_dim is not None:
        d = plan.age_dim
        bands = [lookup.parse_age(n) for n in d.codes.values()]
        src.update(
            age_dim=f"c{d.no}",
            age_total=d.total(),
            age_min=min(b[0] for b in bands if b),
        )
    if years := dynamic_periods._filled_years(src, plan.multi):
        src["years"] = years
    return src


def finish_spec(
    spec, src, plan, dims, parsed, question, tbl_nm, answers, ignore_ages, counted, slots
):
    kind = parsed.get("type")
    if plan.split_sex and (
        plan.multi or kind == "composition" or dynamic_schema.PCT_ASK.search(question)
    ):
        return None, f"{plan.sex_dim.name}에서 칸을 고르지 못함"
    if plan.multi:
        made, why = dynamic_ratios._parts_spec(spec, src, plan, dims, tbl_nm)
        if made and answers:
            # 조사 문항의 응답 비율: 이름은 고른 표 이름이다 (문항과 물은 대상이 표 이름에 있음)
            made["name"] = tbl_nm
            made["parts_op"].update(survey=True, others=answers["others"])
        return made, why
    if kind == "composition" or dynamic_schema.PCT_ASK.search(question):
        made = (
            dynamic_answer._composition(spec, src, plan, dims, question)
            if kind == "composition"
            else None
        )
        if made is None and kind == "composition":
            if axis := dynamic_answer._asked_axis(question):
                return None, f"{axis}별 구성비를 이 표로 낼 수 없음"
            if not dynamic_schema.PCT_ASK.search(question):
                return None, "구성비를 낼 분류를 표에서 찾지 못함"
        if made is None:
            made, why = dynamic_ratios._ratio(
                spec, src, plan, dims, parsed, tbl_nm, question=question
            )
            if made is None:
                return None, why
        spec = made
    else:
        # 비율은 구간이 분자라 이름(전체)에 넣지 않는다 ('출생 중 저체중아(2.5kg 미만) 비율')
        spec["name"] = dynamic_names._with_bands(spec["name"], plan, dims, tbl_nm)
        if plan.split_sex:
            src["by_sex"] = {
                s: {**dynamic_count_axes._sex_override(plan, s), "label": label}
                for s, label in plan.split_sex.items()
            }
        elif plan.sex_dim is not None:
            src["by_sex"] = {
                s: dynamic_count_axes._sex_override(plan, s) for s in ("계", "남", "여")
            }
        if plan.age_dim is not None and parsed.get("ages") and not ignore_ages:
            try:
                codes = lookup._age_codes(src, tuple(parsed["ages"][0]))
            except lookup.AgeMismatch:
                codes = None
            if codes and not counted and len(codes) > 1:
                return None, "비율 · 평균 칸은 연령 구간 여럿을 더할 수 없음"
            # 칸 여럿을 더하는 건수만 부분 ≤ 전체를 본다: 비율 칸 하나(65~69세 사망률)는 전체
            # 연령 비율보다 클 수 있다
            if (
                codes
                and counted
                and (
                    why := dynamic_indicator.part_within_whole(
                        src, src["age_dim"] + "_id", codes, src["age_total"]
                    )
                )
            ):
                return None, why
            if codes:
                # 연령 구간은 칸 고르기 뒤 따로 칸 여러 개를 묶어 더한다: 계산 줄(_cells)에
                # 안 나오므로 판정 요약에 연령 줄을 적게 남긴다 ('30대'를 남자 전체로 읽지 않게)
                spec["age_cells"] = {"band": list(parsed["ages"][0]), "count": len(codes)}
    spec["fixed"] = {"sex": parsed.get("sex") or "계"} if "by_sex" not in src else {}
    if spec["kind"] == "ratio" and not ignore_ages:
        # 연령 분류가 없는 표라 연령 말을 뺐으면(ignore_ages) 적지 않는다: 질문에 남은 연령과
        # 달라 _dynamic_fits 가 이 계산을 버린다 ('미성년 자녀가 없는 비율'의 '미성년')
        spec["fixed"]["ages"] = parsed.get("ages") or None
    if spec["kind"] == "composition":
        spec["fixed"]["type"] = "composition"
    if plan.defaults:
        spec["note"] += (
            f". 말하지 않은 구분은 합계·기본값으로 계산했습니다 ({', '.join(plan.defaults)})"
        )
    if ignore_ages:
        spec["ignore_ages"] = True
    if not spec.get("formula") and (cells := dynamic_names._cells(plan, dims)):
        spec["formula"] = f"KOSIS 공표 값 ({cells})"
    spec["cells"] = dynamic_names._cells(plan, dims)
    if plan.settled:
        spec["settled"] = dynamic_labels.settled_options(plan, dims)
    if preset := (slots or {}).get("preset_settled"):
        # 칸잇기 · 칸 고르기 LLM 이 못 고른 분류를 첫 후보로 답한 것 (first_option): 후보를 남긴다
        spec["settled"] = [*spec.get("settled", []), *preset]
    pair_unit = spec.get("unit") == "쌍" or "(쌍)" in spec["cells"]
    if dynamic_periods.PAIRS_ASKED.search(question) and not pair_unit:
        return None, "질문은 '쌍' 단위인데 표의 칸은 다른 단위"
    return spec, None
