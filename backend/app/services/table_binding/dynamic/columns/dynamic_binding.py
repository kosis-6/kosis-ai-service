"""선택한 표의 항목·분류를 검증하고 조회 명세로 조립한다."""

from __future__ import annotations

import re

from app.services import qa
from app.services.language import agegroup
from app.services.statistics import indicators, lookup, partial_table
from app.services.table_binding import band, cell_name, dynamic_indicator
from app.services.table_binding.dynamic import dynamic_names, dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_ratio_values, dynamic_ratios
from app.services.table_binding.dynamic.columns import (
    dynamic_bands,
    dynamic_count_axes,
    dynamic_labels,
    dynamic_places,
    dynamic_selection,
    dynamic_sexes,
    dynamic_spec,
)


def build(
    tbl_id: str,
    question: str,
    parsed: dict,
    forced: dict[int, str] | None = None,
    slots: dict | None = None,
) -> tuple[dict | None, str | dynamic_selection.Ask | None]:
    if why := dynamic_indicator.other_population(question, tbl_id):
        return None, why
    dims, region_dim, level = dynamic_indicator.schema(tbl_id)
    if not dims or dims[0].no != 0:
        return None, "항목 정보가 없음"
    projection = {}
    if dynamic_indicator.is_projection(tbl_id):
        future_after = indicators._data_years()[1]
        if not dynamic_schema._asks_future(parsed, future_after):
            return None, "장래추계 표는 미래 연도를 물을 때만 씀"
        projection = {
            "future_after": future_after,
            "note": f"{dynamic_schema.NOTE}. {dynamic_schema.PROJECTION_NOTE}",
            "answer_note": dynamic_schema.PROJECTION_ANSWER,
        }
    ignore_ages = False
    if (
        parsed.get("ages")
        and parsed.get("age_group")
        and not dynamic_count_axes._has_age_dim(dims, region_dim)
    ):
        parsed, ignore_ages = {**parsed, "ages": None}, True
    try:
        tbl_nm = lookup._table(tbl_id)["tbl_nm"]
    except Exception:
        tbl_nm = ""
    if subset := dynamic_spec._unasked_subset(question, tbl_nm):
        return None, f"질문에 없는 '{subset}' 대상으로 좁힌 통계표"
    group = (slots or {}).get("table_target")
    chosen = bool((slots or {}).get("table_chosen"))
    named = dynamic_spec._says_table(question, tbl_nm)
    if dynamic_places._is_group(group) and dynamic_schema._norm(group) in dynamic_schema._norm(
        question
    ):
        chosen = True
        question = re.sub(r"\s*".join(map(re.escape, dynamic_schema._norm(group))), " ", question)
    if agegroup.child_counts(question):
        divorce_count = (
            dynamic_indicator.DIVORCE_COUNT.search(question)
            or parsed.get("indicator") == "이혼 건수"
        )
        divorce_table = "이혼" in tbl_nm or any("이혼" in name for name in dims[0].codes.values())
        if divorce_count and not divorce_table:
            return None, "이혼 건수를 물었는데 이 통계표는 이혼 건수를 집계하지 않음"
        if (
            divorce_table
            and "이혼" in question
            and qa.slots.spouse_of(tbl_nm)
            and not re.search(r"외국인?|다문화", question)
        ):
            return None, "질문에 없는 외국인 배우자 조건으로 집계 대상을 좁힌 표"
    dims = dynamic_names._cohort_dimensions(question, tbl_nm, dims)
    if any(not d.codes for d in dims):
        return None, "코호트를 지정하지 않았는데 전체를 집계한 칸이 없음"
    entry_years = qa.slots.entry_cohort_years(question)
    entry_cells = dynamic_names._entry_year_cells(dims, tbl_nm, entry_years)
    entry_dim, entry_codes = next(iter(entry_cells.items()), (None, []))
    if entry_years and (len(entry_cells) != 1 or len(entry_codes) != len(entry_years)):
        return None, "질문의 입국연도 조건을 표의 칸에 반영할 수 없음"
    target = dynamic_selection._table_target(tbl_nm)
    housing = qa.housing_population_condition(question) or parsed.get("housing_condition")
    if housing and "고령자" in target:
        ages = qa.resolved_ages(question)
        if not ages or any(lo < 60 for lo, _ in ages):
            return None, "이 통계표의 집계 대상은 고령자로 한정됨"
    household_asked = dynamic_schema.HOUSEHOLD_ASK.search(
        question
    ) and not dynamic_schema.PERSON_ASK.search(question)
    if household_asked and dynamic_schema.POPULATION_TARGET.search(target):
        return None, "가구 수를 물었는데 이 통계표의 집계 대상은 사람 수"
    mentions = dynamic_places._place_mentions(question)
    birthplaces = [m.name for m in mentions if m.role == "birthplace"]
    birthplace_axes = (
        dynamic_places._birthplace_axes(dims, region_dim, tbl_nm) if birthplaces else set()
    )
    if birthplaces and not birthplace_axes:
        return None, "질문의 출생지 조건을 적용할 분류가 이 통계표에 없음"
    if (
        not (birthplaces or housing)
        and dynamic_ratio_values.PER_AVERAGE.search(question)
        and (avg := dynamic_ratio_values._per_average(tbl_id, dims, region_dim, level))
    ):
        return {**avg, **projection}, None
    try:
        couple = partial_table.active(tbl_id) is None and dynamic_indicator.couple_counted(tbl_id)
    except Exception:
        dynamic_schema.logger.exception("부부 단위 표 확인 실패: %s", tbl_id)
        couple = False
    multi = (slots or {}).get("binding_multi")
    if multi and any(d.no == multi[0] and not set(multi[1]) <= d.codes.keys() for d in dims):
        multi = None
    quiet = (slots or {}).get("binding_quiet")
    answers = None
    if (chosen or named) and multi is None:
        found_by = dynamic_schema._norm(
            f"{tbl_nm} {indicators._survey_of(tbl_id) or ''} 통계표 자료 조사"
        )
        rest = " ".join(w for w in question.split() if dynamic_schema._norm(w) not in found_by)
        said = {*dynamic_labels._text_hits(rest, dims, {region_dim}, tbl_nm), *(forced or {})}
        said |= {u.dim_no for u in band.find([rest], dims, region_dim, tbl_nm)}
        if answers := dynamic_ratios._answer_cells(tbl_id, dims, region_dim, said):
            multi, question = (answers["dim"], answers["codes"], "list"), rest
    if entry_dim is not None:
        forced = {no: code for no, code in (forced or {}).items() if no != entry_dim}
        if len(entry_codes) == 1:
            forced[entry_dim] = entry_codes[0]
        if multi and multi[0] == entry_dim:
            multi = None
        if quiet is not None:
            quiet = {no: value for no, value in quiet.items() if no != entry_dim}
    items = list(((slots or {}).get("conditions") or {}).get("items") or [])
    from app.services.table_binding import binding

    comp = binding._composition_cell(question, dims, {region_dim, *(forced or {})})
    if comp is not None:
        forced = {**(forced or {}), comp[0]: comp[1]}
    literal = dynamic_labels._text_hits(question, dims, {region_dim}, tbl_nm)
    category = None
    settled_dims = {region_dim} | ({comp[0]} if comp else set())
    summed = dynamic_labels._category_sum(question, dims, settled_dims | set(literal), tbl_nm)
    if summed is None and literal and dynamic_selection._asks_one_count(question, parsed):
        same = dynamic_labels._category_sum(question, dims, settled_dims, tbl_nm)
        if same and set(literal.get(same[0][0], ())) == set(same[0][1]):
            summed = same
    if multi is None and summed:
        multi, category = summed
    elif multi and summed and summed[0][0] == multi[0] and set(summed[0][1]) == set(multi[1]):
        category = summed[1]
    share_total = None
    if multi is None and parsed.get("type") == "composition":
        from app.services.table_binding import shares

        if found := shares.find(question, tbl_id, dims, region_dim, tbl_nm):
            axis_dim, share_total, members = found
            multi, category = (axis_dim.no, members, "share"), None
    choose_parsed = parsed
    split = (
        None
        if multi
        else dynamic_sexes._sex_split_cells(question, dims, {region_dim, *literal}, tbl_nm)
    )
    if split and split[0] not in (forced or {}):
        no, whole, sexes = split
        sex = parsed.get("sex") or "계"
        if dynamic_sexes._both_sexes_compared(question, parsed):
            multi = (no, [sexes["남"], sexes["여"]], "compare")
        else:
            forced = {**(forced or {}), no: sexes.get(sex, whole)}
            if sex in sexes:
                choose_parsed = {**parsed, "sex": "계"}
    bands = {
        u.dim_no: (list(u.codes), u.label)
        for u in band.find([question, *items], dims, region_dim, tbl_nm)
        if u.defined
        or u.dim_no not in literal
        or set(literal[u.dim_no]) == set(u.codes)
        or not set(literal[u.dim_no]) & set(u.codes)
    }
    for no, (codes, label) in ((slots or {}).get("band_cover") or {}).items():
        bands[int(no)] = (list(codes), label)
    for no, (codes, tiled) in dynamic_count_axes._child_count_cells(
        question, dims, {region_dim}, tbl_nm
    ).items():
        if tiled and no not in bands:
            lo, hi = next(iter(agegroup.child_counts(question)))
            label = f"{lo}명 이상" if hi is None else f"{lo}~{hi}명"
            bands[no] = (codes, label)
    for no, (codes, tiled) in dynamic_count_axes._order_cells(question, dims, {region_dim}).items():
        if tiled and no not in bands:
            bands[no] = (
                codes,
                dynamic_count_axes._order_label(next(iter(agegroup.birth_orders(question)))),
            )
    excluded_axes = set()
    for w in band.asked_words([question, *items]):
        if band.excludes_word(question, w.word):
            axes = {
                no
                for no, (_, label) in bands.items()
                if dynamic_schema._norm(f"{w.word} 제외") in dynamic_schema._norm(label)
            }
            if not axes:
                return None, f"질문의 '{w.word}' 제외 조건을 이 표에서 계산할 수 없음"
            excluded_axes.update(axes)
            continue
        named = any(
            dynamic_schema._norm(w.word) in dynamic_schema._norm(n)
            for d in dims
            for n in d.codes.values()
        )
        if not named and not any(
            dynamic_schema._norm(w.word) in dynamic_schema._norm(label)
            for _, label in bands.values()
        ):
            return None, f"질문의 '{w.word}'({w.range})를 이 표의 칸으로 만들 수 없음"
    if unplaced := band.unplaced_asks(" ".join([question, *items]), dims, region_dim):
        return None, f"질문의 '{unplaced[0]}'을 이 표의 칸으로 만들 수 없음"
    item_ages = None if 0 in bands else dynamic_bands._item_age_band(parsed, dims, region_dim)
    if isinstance(item_ages, dynamic_bands.BandMiss):
        return None, item_ages
    if item_ages:
        bands[0] = item_ages
        choose_parsed = {**choose_parsed, "ages": None}
    plan, why = dynamic_selection.choose(
        question,
        choose_parsed,
        dims,
        region_dim,
        forced,
        tbl_nm,
        couple,
        multi,
        quiet,
        bands or None,
        chosen=chosen,
    )
    if plan and category and plan.multi and list(plan.multi[1]) == list(multi[1]):
        plan.multi_word = category
    if plan and share_total and plan.multi and plan.multi[2] == "share":
        plan.share_total, plan.multi_dim = share_total, axis_dim
    if plan and split and plan.multi and plan.multi[0] == split[0]:
        whole_dim = next(x for x in dims if x.no == split[0])
        plan.multi_name = dynamic_selection._label_name(whole_dim.codes[split[1]])
    if plan and plan.part_of:
        no, part, whole = plan.part_of
        src0 = {
            "table": tbl_id,
            "item_id": whole,
            "filters": dynamic_count_axes._filters(plan, dims, region_dim),
        }
        if dynamic_indicator.part_within_whole(src0, "item_id", [part], whole) is not None:
            return None, "항목에서 칸을 고르지 못함"
    if (
        plan
        and plan.with_total
        and (why := dynamic_spec._total_plus_others(plan, dims, region_dim, tbl_id))
    ):
        return None, why
    if plan and entry_dim is not None:
        picked = (
            plan.multi[1]
            if plan.multi and plan.multi[0] == entry_dim
            else [plan.pick.get(entry_dim)]
        )
        if set(picked) != set(entry_codes):
            return None, "질문의 입국연도 조건을 선택한 칸에 반영할 수 없음"
    if (seen := (slots or {}).get("seen")) is not None:
        seen["plan"] = plan
    dynamic_count_axes._report_cells(slots, plan, dims, parsed, region_dim)
    if plan is None:
        items = list(((slots or {}).get("conditions") or {}).get("items") or [])
        if not isinstance(why, dynamic_selection.Ask) and (
            miss := dynamic_bands._band_miss([*items, question], dims, region_dim)
        ):
            return None, miss
        return None, why
    chosen_places = dynamic_places._chosen_places(plan, dims, region_dim)
    birthplace_cells = [cell for d, cell in chosen_places if d.no in birthplace_axes]
    if any(
        not any(dynamic_places._named_place(cell, [place]) for cell in birthplace_cells)
        for place in birthplaces
    ):
        return None, "질문의 출생지 조건이 선택한 칸에 반영되지 않음"
    if ignore_ages:
        expr = dynamic_schema._norm((parsed.get("age_group") or {}).get("expr") or "")
        names = [
            dynamic_schema._norm(d.codes[plan.matched[d.no]]) for d in dims if d.no in plan.matched
        ]
        names += [dynamic_schema._norm(tbl_nm)] + [
            dynamic_schema._norm(w) for w in (slots or {}).get("table_words") or [] if w
        ]
        if not expr or not any(expr in n for n in names):
            return None, "질문의 연령 조건을 표의 칸에 반영할 수 없음"
    if why := dynamic_bands.uncovered(slots, plan, dims, parsed, region_dim, question, tbl_nm):
        return None, why
    if why := dynamic_spec._joined_total(question, plan, dims, region_dim):
        return None, why
    miss = dynamic_bands._band_miss([question], dims, region_dim)
    if miss and not ({miss.dim_no} & (set(plan.matched) | set(plan.bands) | set(plan.settled))):
        return None, miss
    src = dynamic_spec.build_source(tbl_id, level, plan, dims, region_dim, excluded_axes)
    unit, whole = dynamic_indicator._unit(
        tbl_id, plan.pick[0], dynamic_schema._unit_cells(plan, dims, region_dim)
    )
    unit = dynamic_schema._member_unit(
        plan, dims, dynamic_schema._name_unit(plan, dims, unit or "")
    )
    counted = unit in dynamic_schema.COUNT_UNITS and whole
    if item_ages and len(item_ages[0]) > 1 and not counted:
        return None, "비율 · 평균 칸은 연령 구간 여럿을 더할 수 없음"
    picked_names = [d.codes[c] for d in dims if (c := plan.pick.get(d.no)) in d.codes]
    if (
        counted
        and dynamic_ratio_values.AVERAGE_ASK.search(question)
        and not any("평균" in n for n in [tbl_nm, *picked_names])
    ):
        return None, "평균을 물었는데 이 통계표의 칸은 건수"
    display_unit = unit
    if counted and (household_unit := dynamic_schema.HOUSEHOLD_UNITS.get(unit)):
        if dynamic_selection.counts_households(target, plan, dims[0]):
            display_unit = household_unit
        elif household_asked:
            return None, "가구 수를 물었는데 고른 칸은 사람 수(단위 명)를 센 칸"
    if housing:
        if not counted or display_unit not in ("명", "천명"):
            return None, "거주 인원을 물었는데 고른 칸은 사람 수를 집계하지 않음"
        if not any(
            dynamic_schema._norm(housing) in dynamic_schema._norm(d.codes[plan.pick[d.no]])
            for d in dims
            if d.no != region_dim and d.no in plan.pick
        ):
            return None, f"'{housing}' 조건이 선택한 칸에 반영되지 않음"
    strip_age = bool(
        plan.age_dim
        and parsed.get("ages")
        and parsed.get("type") != "composition"
        and not dynamic_schema.PCT_ASK.search(question)
    )
    places = [cell for _, cell in chosen_places]
    base_name, joined = dynamic_names._name_joined(
        parsed, dims, plan, counted, strip_age, unit, target, question, tbl_nm
    )
    name = dynamic_places._place_name(
        base_name,
        mentions,
        places,
        target,
        counted,
    )
    name = dynamic_spec._one_of_joined(name)
    whole_table = dynamic_selection._whole_table(plan, dims, region_dim)
    by_group = counted and display_unit in ("명", "천명") and dynamic_places._is_group(group)
    by_group = by_group and (
        whole_table or dynamic_schema._norm(group) not in dynamic_schema._norm(name)
    )
    if by_group:
        name = dynamic_places._group_name(group, name, tbl_nm, whole_table)
    if base := dynamic_schema.PER_UNITS.get(unit):
        display_unit = f"{base} {'건' if re.search(r'혼인|이혼', name) else '명'}"
    spec = {
        "name": name,
        "unit": display_unit,
        "kind": "count" if counted else "value",
        "method": "lookup",
        "dynamic": True,
        "note": dynamic_schema.OTHER_TABLE_NOTE
        if indicators.canonical_name(name)
        else dynamic_schema.NOTE,
        "sources": [src],
        **projection,
        **({"couple": True} if plan.couple else {}),
        **(
            {"elsewhere": elsewhere}
            if (elsewhere := dynamic_places._elsewhere(parsed, places, mentions))
            else {}
        ),
        **({"ages_in_filters": True} if item_ages else {}),
    }
    if len(child_counts := agegroup.child_counts(question)) == 1:
        spec["child_count"] = list(next(iter(child_counts)))
    axis = next((d.name for d in dims if d.no == region_dim), "")
    if cell_name.needs(joined, axis) and not by_group:
        spec["name_cells"] = {"rule": name, "table": tbl_nm, "axis": axis, "unit": display_unit}
    return dynamic_spec.finish_spec(
        spec, src, plan, dims, parsed, question, tbl_nm, answers, ignore_ages, counted, slots
    )
