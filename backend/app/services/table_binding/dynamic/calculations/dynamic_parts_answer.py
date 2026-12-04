"""표의 지역·항목을 비교하거나 합산한 수치의 답변을 구성한다."""

from __future__ import annotations

from app.services import qa
from app.services.qa.patterns import SUPPRESSED_WHY
from app.services.statistics import indicators, lookup
from app.services.table_binding.dynamic import dynamic_names, dynamic_periods, dynamic_schema
from app.services.table_binding.dynamic.calculations import (
    dynamic_answer,
    dynamic_parts,
    dynamic_ratios,
)


def _parts_by_region(results: list, parsed: dict, spec: dict) -> dict:
    done = [(region, answer) for region, answer in results if answer["status"] == "ok"]
    if not done:
        return results[0][1]
    first = done[0][1]["result"]
    parts = [answer["result"] for _, answer in done]
    unit = first.get("unit") or ""
    name = first.get("indicator") or spec["name"]
    summed = spec["parts_op"]["op"] == "sum"
    labels = (first.get("parts_op") or {}).get("labels") or []
    if summed and not spec["parts_op"].get("word") and len(labels) > 1:
        name = f"{'·'.join(labels)} {name}"
    periods = {
        tuple((part.get("parts_op") or {}).get("years") or [part.get("year")]) for part in parts
    }
    period = next(iter(periods)) if len(periods) == 1 else ()
    when = (
        f"{period[0]}~{period[-1]}년 " if len(period) > 1 else f"{period[0]}년 " if period else ""
    )
    pairs = [
        (part.get("region") or region, part.get("value"))
        for (region, _), part in zip(done, parts, strict=True)
    ]
    if summed and period and all(value is not None for _, value in pairs):
        listed = ", ".join(f"{region} {qa._val(value, unit)}" for region, value in pairs)
        lead = f"{when}지역별 {name}: {listed}입니다."
        if len(pairs) == 2:
            (high, highest), (low, lowest) = sorted(pairs, key=lambda item: -item[1])
            if highest == lowest:
                lead += " 두 지역의 값이 같습니다."
            else:
                gap = round(
                    highest - lowest,
                    max(dynamic_answer._decimals(highest), dynamic_answer._decimals(lowest)),
                )
                times = f" ({round(highest / lowest, 2)}배)" if lowest > 0 else ""
                lead += f" {qa._josa(high, '이가')} {low}보다 {qa._val(gap, unit)} 많습니다{times}."
    else:
        lead = f"{when}지역별 {name} 결과입니다."
    if missing := [region for region, answer in results if answer["status"] != "ok"]:
        lead += f" {qa._josa(', '.join(missing), '은는')} 요청한 값을 계산하지 못했습니다."
    blocks, footers = [], []
    for region, answer in done:
        lines = answer["answer"].splitlines()
        footers.extend(line for line in lines if line.startswith(("출처:", "통계표:")))
        body = [line for line in lines if line and not line.startswith(("출처:", "통계표:"))]
        blocks.append("\n".join([f"[{region}]", *body]))
    result = qa._combine(parts, by="region")
    result.update(indicator=first.get("indicator"), unit=unit, method="dynamic")
    return {
        "status": "ok",
        "answer": "\n\n".join([lead, *blocks, "\n".join(dict.fromkeys(footers))]).strip(),
        "parsed": {**done[0][1]["parsed"], "regions": parsed["regions"]},
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }


def _parts_answer_one(
    parsed: dict, spec: dict, question: str, region: str | indicators.RegionSet | None = None
) -> dict:
    op = spec["parts_op"]
    if op["op"] == "share":
        return dynamic_parts._share_answer(parsed, spec, question)
    both = parsed.get("split_sex") or qa.slots.BOTH_SEX.search(question)
    if both and dynamic_parts.survey_by_sex(spec):
        return dynamic_parts._survey_sexes({**parsed, "split_sex": True}, spec)
    region = region or (parsed.get("regions") or ["전국"])[0]
    year = parsed.get("year") or lookup._years(spec["sources"][0])[1]
    sex = parsed.get("sex") or "계"
    y0, y1 = parsed.get("start_year"), parsed.get("end_year")
    if op["op"] == "list" and (len(parsed.get("regions") or []) > 1 or (y0 and y1 and y0 < y1)):
        why = "분류별 목록은 지역 하나 · 한 해만 계산함"
        return {"status": "unsupported", "answer": why, "result": {"status": "unsupported"}}
    years = list(range(y0, y1 + 1)) if op["op"] == "sum" and y0 and y1 and y0 < y1 else [year]
    filled_note = ""
    if not parsed.get("year") and len(years) == 1 and op["op"] in ("compare", "sum"):
        filled = dynamic_periods._latest_filled_year(spec, op, region, sex, year)
        if filled != year:
            filled_note = f"{year}년 값이 아직 없는 칸이 있어 {filled}년 값으로 계산했습니다"
            year, years = filled, [filled]
    rows, first = [], None
    code_of: dict[int, str] = {}
    cells = []
    outer = lookup.EMPTY_FLAGS.get()
    for code, label in zip(op["codes"], op["labels"], strict=True):
        total_of_code = 0
        hidden = False
        for y in years:
            marks: list = []
            token = lookup.EMPTY_FLAGS.set(marks)
            try:
                r = lookup.value(dynamic_answer._set_code(spec, op["col"], code), region, y, sex)
            finally:
                lookup.EMPTY_FLAGS.reset(token)
            if outer is not None:
                outer += marks
            if r.get("status") != "ok" and op["op"] in ("rank", "list"):
                total_of_code = None
                break
            if r.get("status") != "ok":
                return {"status": r.get("status"), "answer": r.get("reason") or "", "result": r}
            first = first or r
            cells.append(r.get("source_cell"))
            if r.get("value") is None:
                total_of_code = None
                hidden = bool(marks) and all(m == lookup.HIDDEN for m in marks)
                break
            total_of_code += r["value"]
        rows.append(
            {"label": label, "value": total_of_code, **({"hidden": True} if hidden else {})}
        )
        code_of[id(rows[-1])] = code
    filled = {x["label"] for x in rows if x["value"] is not None}
    rows = [x for x in rows if x["value"] is not None or x["label"] not in filled]
    if first is None:
        return {"status": "missing_data", "answer": "", "result": {"status": "missing_data"}}
    if spec.get("area") and first.get("region") == "전국":
        first = {**first, "region": spec["area"]}
    unit, name = first.get("unit") or "", spec["name"]
    if op.get("whole") and dynamic_names._counts_indicator(parsed.get("indicator"), spec):
        name = parsed["indicator"]
    when = f"{years[0]}~{years[-1]}년" if len(years) > 1 else f"{year}년"
    where = f"{when} {first.get('region') or region}"
    valid = [x for x in rows if x["value"] is not None]
    hidden = [x for x in rows if x.get("hidden")]

    def val(v):
        return qa._val(v, unit)

    def shown(x):
        return dynamic_schema.HIDDEN_TEXT if x.get("hidden") else val(x["value"])

    if op["op"] == "sum" and len(valid) != len(rows):
        gone = [x for x in rows if x["value"] is None]
        missing = ", ".join(x["label"] for x in gone)
        reason = f"{where}의 {missing} 자료가 없어 요청한 합계를 계산할 수 없습니다."
        result = {
            **{k: first[k] for k in ("source", "basis", "tbl_id", "url") if k in first},
            "status": "missing_data",
            "indicator": name,
            "reason": reason,
        }
        if all(x.get("hidden") for x in gone):
            result.update(
                reason=f"{where}의 {missing} 칸은 값이 'X'로 표시되어 요청한 합계를 계산할 수 "
                f"없습니다. {SUPPRESSED_WHY}",
                suppressed=True,
                hidden_cells=f"{op['dim']} {missing}",
                visible=[f"{x['label']} {val(x['value'])}" for x in valid],
            )
        return {"status": result["status"], "answer": result["reason"], "result": result}
    if not valid:
        result = {"status": "missing_data"}
        if hidden and len(hidden) == len(rows):
            names = ", ".join(x["label"] for x in hidden)
            result.update(suppressed=True, hidden_cells=f"{op['dim']} {names}")
        return {"status": "missing_data", "answer": "", "result": result}

    lines: list[str] = []
    aside: list[list] = []
    if op["op"] == "sum":
        total = sum(x["value"] for x in valid)
        names = "·".join(x["label"] for x in valid)
        text = f"{where}의 {names} {qa._josa(name, '은는')} 합해서 {val(total)}입니다."
        if op.get("word"):
            text = f"{where}의 {qa._josa(name, '은는')} {val(total)}입니다."
        lines = ["합계에 포함된 구분:"]
        lines += [f"- {x['label']}: {val(x['value'])}" for x in rows]
        lines.append(f"- 합계: {val(total)}")
        value = total
        done = {"op": "sum", "labels": [x["label"] for x in valid]}
    elif op["op"] == "compare" and len(valid) < 2:
        only = valid[0]
        text = f"{where}의 {qa._josa(only['label'], '은는')} {val(only['value'])}입니다."
        if hidden:
            names = ", ".join(x["label"] for x in hidden)
            text += f" {qa._josa(names, '은는')} 값이 'X'(비밀보호로 비공개)라 비교할 수 없습니다."
        lines = [f"- {x['label']}: {shown(x)}" for x in rows]
        value = only["value"]
        done = {"op": "value", "labels": [only["label"]]}
    elif op["op"] == "compare":
        hi, lo = (
            sorted(valid, key=lambda x: -x["value"])[0],
            sorted(valid, key=lambda x: x["value"])[0],
        )
        places = max(dynamic_answer._decimals(hi["value"]), dynamic_answer._decimals(lo["value"]))
        diff = round(hi["value"] - lo["value"], places)
        times = f" ({round(hi['value'] / lo['value'], 2)}배)" if lo["value"] else ""
        about = f"{qa._josa(name, '은는')} " if op.get("subject", name) else ""
        more = (
            "많습니다"
            if spec.get("kind") == "count" or unit in dynamic_schema.COUNT_UNITS
            else "높습니다"
        )
        if unit in ("년", "세"):
            more, times = "깁니다" if unit == "년" else more, ""
        text = (
            f"{where}의 {about}{qa._josa(hi['label'], '이가')} "
            f"{lo['label']}보다 {val(diff)} {more}{times}."
        )
        lines = [f"- {x['label']}: {val(x['value'])}" for x in rows]
        value = diff
        done = {"op": "compare", "higher": hi["label"], "lower": lo["label"], "diff": val(diff)}
        if lo["value"]:
            done["times"] = round(hi["value"] / lo["value"], 2)
    elif op["op"] == "list":
        text = f"{where}의 {op['dim']} {qa._josa(name, '은는')} 다음과 같습니다."
        lines = [f"- {x['label']}: {shown(x)}" for x in rows]
        if op.get("survey"):
            top = max(valid, key=lambda x: x["value"])
            who = {"남": "남성 ", "여": "여성 "}.get(sex, "")
            text = (
                f"{when} '{name}'에서 {who}응답 비율이 가장 높은 것은 "
                f"'{top['label']}'({val(top['value'])})입니다."
            )
            if len(rows) > dynamic_ratios.SHOWN_ANSWERS:
                shares = sorted(valid, key=lambda x: -x["value"])[: dynamic_ratios.SHOWN_ANSWERS]
                lines = [f"- {x['label']}: {shown(x)}" for x in shares]
                lines.append(f"- 그 밖의 응답 {len(rows) - len(shares)}개")
            for code, label, other in op["others"]:
                r = lookup.value(dynamic_answer._set_code(spec, op["col"], code), region, year, sex)
                if r.get("value") is not None:
                    lines.append(f"- {label}: {qa._val(r['value'], other)}")
                    aside.append([label, r["value"], other])
        value = None
        done = {"op": "list", "dim": op.get("dim"), "labels": [x["label"] for x in rows]}
        if op.get("survey"):
            done["survey"] = True
    else:
        m = dynamic_answer.TOP_N.search(question)
        n = int(m[1] or m[2]) if m else (parsed.get("top") or 3)
        nested = dynamic_parts._confirmed_totals(spec, op["col"], rows, code_of)
        valid = [x for x in valid if not any(x is t for t in nested)]
        kinds = [
            x for x in valid if not dynamic_schema._not_a_category(x["label"], op.get("dim") or "")
        ]
        outside = [x for x in valid if x not in kinds] if len(kinds) >= 2 else []
        valid = kinds if len(kinds) >= 2 else valid
        rest = sum(x["value"] for x in valid[1:])
        if len(valid) > 2 and valid[0] is rows[0] and rest and valid[0]["value"] >= rest * 0.95:
            valid = valid[1:]
        low = bool(qa.patterns.said_order(question))
        top = sorted(valid, key=lambda x: x["value"] if low else -x["value"])[:n]
        shares = unit == "%"
        most = ("낮은" if shares else "적은") if low else ("높은" if shares else "많은")
        what = dynamic_schema.axis_label(op.get("dim") or "")
        names_top = [f"{x['label']}({val(x['value'])})" for x in top]
        about = qa._josa(name, "이가")
        if m and len(top) > 1:
            text = (
                f"{where}의 {what} 가운데 {about} 가장 {most} {len(top)}개는 "
                f"{', '.join(names_top)}입니다."
            )
        else:
            text = f"{where}에서 {about} 가장 {most} {qa._josa(what, '은는')} {names_top[0]}입니다."
            if len(top) > 1:
                text += f" 그다음은 {', '.join(names_top[1:])}입니다."
        lines = [f"{i}. {x['label']}: {val(x['value'])}" for i, x in enumerate(top, 1)]
        if nested:
            names = ", ".join(x["label"] for x in nested)
            lines.append(f"※ {names}: 다른 칸들의 합계라 순위에서 뺐습니다.")
        if outside:
            names = ", ".join(x["label"] for x in outside)
            lines.append(f"※ {names}: {op.get('dim')}의 갈래가 아니라 순위에서 뺐습니다.")
        if hidden:
            names = ", ".join(x["label"] for x in hidden)
            lines.append(f"※ {names}: 값이 'X'(비밀보호로 비공개)라 순위에서 뺐습니다.")
        value = top[0]["value"]
        done = {"op": "rank", "dim": op.get("dim"), "top": len(top), "of": len(valid)}
        done["labels"] = [x["label"] for x in top]
        done["values"] = [val(x["value"]) for x in top]
        done["ranked"] = [x["label"] for x in valid]
        if low:
            done["low"] = True
    if spec.get("answer_note"):
        text += " " + spec["answer_note"]
    spouse = dynamic_parts._spouse_side(question, op.get("dim") or "")
    if spouse:
        text = f"{spouse.pop('lead')}\n{text}"
    result = {
        "status": "ok",
        "method": "dynamic",
        "indicator": name,
        "unit": unit,
        "year": year,
        "region": first.get("region"),
        "value": value,
        "categories": rows,
        "parts_op": {
            **done,
            "axis": "응답" if op.get("survey") else dynamic_schema.axis_label(op.get("dim") or ""),
            **({"years": [years[0], years[-1]]} if len(years) > 1 else {}),
        },
        **{k: first.get(k) for k in ("source", "basis", "tbl_id", "url", "is_projection")},
        **({"changed_condition": spouse} if spouse else {}),
        **({"sex": sex, "aside": aside} if op.get("survey") else {}),
    }
    if cells and all(cells):
        result["source_cell"] = {"op": op["op"], "cells": cells}
    notes = [spec.get("note")] if spec.get("note") else []
    notes += [filled_note] if filled_note else []
    tail = [f"※ {n}" for n in notes]
    tail += [f"출처: {result['source']} ({result['basis']})", f"통계표: {result['url']}"]
    return {
        "status": "ok",
        "answer": "\n".join([text, "", *lines, *tail]),
        "parsed": {**parsed, "dynamic_spec": spec, "indicator": name},
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }
