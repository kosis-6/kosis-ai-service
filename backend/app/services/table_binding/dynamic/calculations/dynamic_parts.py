"""같은 표의 성별·지역·분류를 나눠 통계값을 계산한다."""

from __future__ import annotations

import re

from starlette.concurrency import run_in_threadpool

from app.core.stats_db import StatsTableMissing
from app.services import qa
from app.services.retrieval import search
from app.services.statistics import indicators, lookup, partial_table
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_names, dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_answer, dynamic_parts_answer

SPOUSE_WORD = re.compile(r"배우자")


SPOUSE_SIDE = re.compile(r"(?:외국인\s*)?(아내|남편)")


def _spouse_side(question: str, dim_name: str) -> dict | None:
    """'배우자'를 물었는데 한쪽 기준인 표로 답했으면 그 쪽을 밝힌다.

    Returns:
        아내나 남편 쪽으로 답했다는 바꾼 조건. 질문이 한쪽을 직접 말했거나 한쪽 기준 표가 아니면
        None.
    """
    if not SPOUSE_WORD.search(question) or SPOUSE_SIDE.search(question):
        return None
    if not (m := SPOUSE_SIDE.search(dim_name)):
        return None
    side = m[0].replace(" ", "")
    side = side.replace("외국인", "외국인 ") if side.startswith("외국인") else side
    other = side.replace(m[1], "남편" if m[1] == "아내" else "아내")
    return {
        "name": "배우자",
        "from": "배우자 (아내 · 남편)",
        "to": side,
        "others": [],
        "applied": {},
        "because": "one_side_table",
        "lead": f"이 통계표는 {side} 기준이라 {dim_name}로 답합니다. "
        f"{other} 기준은 따로 물어 주세요.",
    }


def survey_by_sex(spec: dict | None) -> bool:
    """조사 문항의 응답 비율을 남 · 여로도 낼 수 있는 계산 방법인가."""
    return bool(
        spec
        and (spec.get("parts_op") or {}).get("survey")
        and {"남", "여"} <= set(spec["sources"][0].get("by_sex") or {})
    )


def _survey_sexes(parsed: dict, spec: dict) -> dict:
    """조사 문항의 남녀 응답 비율을 나란히 계산한다.

    Returns:
        남녀를 함께 담은 결과. 한쪽이라도 값이 없으면 그 결과.
    """
    both = []
    for sex in ("남", "여"):
        one = dynamic_indicator.parts_answer({**parsed, "sex": sex, "split_sex": False}, spec, "")
        if one["status"] != "ok":
            return one
        both.append(one["result"])
    unit, names = both[0]["unit"], ("남성", "여성")
    value = [{c["label"]: c["value"] for c in r["categories"]} for r in both]
    labels = [c["label"] for c in both[0]["categories"] if c["label"] in value[1]]

    def shown(x, u=unit):
        return "자료 없음" if x is None else qa._val(x, u)

    tops = [max((v, k) for k, v in one.items() if v is not None) for one in value]
    said = ", ".join(f"{n}은 '{k}'({shown(v)})" for n, (v, k) in zip(names, tops, strict=True))
    lines = [f"- {k}: 남성 {shown(value[0][k])}, 여성 {shown(value[1][k])}" for k in labels]
    for (label, men, u), (_, women, _) in zip(both[0]["aside"], both[1]["aside"], strict=False):
        lines.append(f"- {label}: 남성 {shown(men, u)}, 여성 {shown(women, u)}")
    result = {
        **{k: v for k, v in both[0].items() if k not in ("sex", "aside", "source_cell")},
        "categories": [
            {"label": k, "value": None, "values": [v[k] for v in value]} for k in labels
        ],
    }
    result["parts_op"] = {**result["parts_op"], "sexes": list(names)}
    tail = [f"※ {spec['note']}"] if spec.get("note") else []
    tail += [f"출처: {result['source']} ({result['basis']})", f"통계표: {result['url']}"]
    text = f"{result['year']}년 '{spec['name']}'에서 응답 비율이 가장 높은 것은 {said}입니다."
    return {
        "status": "ok",
        "answer": "\n".join([text, "", *lines, *tail]),
        "parsed": {**parsed, "sex": "계", "dynamic_spec": spec, "indicator": spec["name"]},
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }


def parts_answer(parsed: dict, spec: dict, question: str) -> dict:
    regions = parsed.get("regions") or []
    if len(regions) < 2 or spec["parts_op"]["op"] not in ("sum", "compare"):
        return dynamic_parts_answer._parts_answer_one(parsed, spec, question)
    if parsed.get("type") == "trend" or parsed.get("pairs"):
        why = "연도와 지역을 함께 나눈 항목 합계·비교는 이 표에서 바로 계산할 수 없습니다."
        return {"status": "unsupported", "answer": why, "result": {"status": "unsupported"}}
    if parsed.get("aggregate") == "sum":
        name = parsed.get("group") or " + ".join(regions)
        return dynamic_parts_answer._parts_answer_one(
            parsed, spec, question, indicators.RegionSet(name, tuple(regions))
        )
    results = [
        (
            region,
            dynamic_parts_answer._parts_answer_one({**parsed, "regions": [region]}, spec, question),
        )
        for region in regions
    ]
    return dynamic_parts_answer._parts_by_region(results, parsed, spec)


def _share_answer(parsed: dict, spec: dict, question: str) -> dict:
    """한 분류를 빠짐없이 나눈 칸마다의 비중 (구성비).

    분모는 그 표의 합계 칸이다.
    """
    op = spec["parts_op"]
    region = (parsed.get("regions") or ["전국"])[0]
    sex = parsed.get("sex") if parsed.get("sex") in ("남", "여") else "계"
    year = parsed.get("year") or parsed.get("end_year") or lookup._years(spec["sources"][0])[1]
    whole = lookup.value(dynamic_answer._set_code(spec, op["col"], op["total"]), region, year, sex)
    if whole.get("status") != "ok" or not whole.get("value"):
        result = whole if whole.get("status") != "ok" else {"status": "missing_data"}
        return {"status": result["status"], "answer": result.get("reason") or "", "result": result}
    parts = []
    for code, label in zip(op["codes"], op["labels"], strict=True):
        value = lookup.value(
            dynamic_answer._set_code(spec, op["col"], code), region, year, sex
        ).get("value")
        if value is not None:
            parts.append(
                {"label": dynamic_names._share_label(label, op["labels"]), "count": int(value)}
            )
    total = int(whole["value"])
    for p in parts:
        p["share"] = round(p["count"] / total * 100, 2)
    if len(parts) < 2:
        return {"status": "missing_data", "answer": "", "result": {"status": "missing_data"}}
    if not all(re.match(r"\s*\d", p["label"]) for p in parts):
        parts.sort(key=lambda p: -p["count"])
    what = dynamic_schema.axis_label(op.get("dim") or "")
    subject = op["counted"]
    result = {
        **{
            k: whole.get(k) for k in ("source", "basis", "tbl_id", "url", "notes", "region", "year")
        },
        "status": "ok",
        "method": "dynamic",
        "indicator": f"{what}별 {subject} 구성",
        "kind": "composition",
        "unit": "%",
        "count_unit": spec.get("unit") or whole.get("unit") or "명",
        "formula": "항목별 값 ÷ 합계 × 100",
        "sex": sex,
        "by": what,
        "subject": f"{what}별 {subject}",
        "total": total,
        "parts": parts,
        "asked": parsed.get("asked") or {},
    }
    return {
        "status": "ok",
        "answer": f"{qa.summary(result)}\n\n{qa.render(result)}".strip(),
        "parsed": {**parsed, "dynamic_spec": spec, "indicator": result["indicator"]},
        "result": result,
        "sources": qa.sources(result),
        "trace": {},
    }


def _confirmed_totals(spec: dict, col: str, rows: list[dict], code_of: dict[int, str]) -> list:
    """_nested_totals 가 고른 묶음 합계 가운데 표 전체(모든 지역 · 연도)에서도 합이 맞는 줄.

    작은 값끼리는 한 곳에서 우연히 합이 맞을 수 있다 ('태국 5 = 중국 3 + 베트남 2'). 표 전체를 볼 수
    없으면(칸만 받은 표) 이 한 곳의 합으로 본다.
    """
    src = spec["sources"][0]
    fixed = {k: v for k, v in (src.get("filters") or {}).items() if k != col}
    item = None if col == "item_id" else src.get("item_id")
    out = []
    for i, members in dynamic_schema._nested_totals(rows):
        num = [code_of[id(rows[j])] for j in members]
        pairs = []
        if partial_table.active(src["table"]) is None:
            try:
                got = dynamic_indicator._part_rows(
                    src["table"], col, num, code_of[id(rows[i])], fixed, item
                )
            except Exception:
                dynamic_schema.logger.exception("묶음 합계 확인 실패: %s", src["table"])
                continue
            pairs = [(n, d) for n, d, *_ in got if n is not None and d is not None]
        if all(abs(n - d) <= max(0.5, abs(d) * 1e-6) for n, d in pairs):
            out.append(rows[i])
    return out


async def with_sex_tables(spec: dict, tbl_id: str) -> dict:
    """성별마다 표가 따로인 통계('…(남)' · '…(여)')의 계산 방법에 성별마다 읽을 표를 적는다.

    성별 칸이 있는 표처럼 남녀 비교와 성별 바꾸기를 같은 칸으로 계산한다. 짝이 되는 표나 같은 이름의
    칸이 없으면 그대로 둔다.
    """
    sources = spec.get("sources") or []
    if len(sources) != 1 or sources[0].get("by_sex") or spec["kind"] not in ("count", "value"):
        return spec
    tables = await search.load_tables()
    here = next((t for t in tables if t["tbl_id"] == tbl_id), None)
    if here is None or not here.get("sex_tables"):
        return spec
    by_sex = {}
    for sex, other in here["sex_tables"].items():
        try:
            over = await run_in_threadpool(_same_cells, sources[0], other)
        except StatsTableMissing:
            over = None
        if over is None:
            return spec
        by_sex[sex] = over
    fixed = {k: v for k, v in (spec.get("fixed") or {}).items() if k != "sex"}
    return {**spec, "sources": [{**sources[0], "by_sex": by_sex}], "fixed": fixed}


def _same_cells(src: dict, tbl_id: str) -> dict | None:
    """이름이 같은 칸을 다른 표에서 찾는다.

    Returns:
        다른 표에서 읽을 출처. 하나라도 없으면 None.
    """
    if src["table"] == tbl_id:
        return {}
    here = {d.col: d for d in dynamic_indicator.schema(src["table"])[0]}
    there = {d.col: d for d in dynamic_indicator.schema(tbl_id)[0]}
    if age := src.get("age_dim"):
        if f"{age}_id" not in there or there[f"{age}_id"].codes != here[f"{age}_id"].codes:
            return None

    def same(col: str, codes):
        if col not in here or col not in there:
            return None
        if isinstance(codes, (list, tuple)):
            got = [same(col, c) for c in codes]
            return None if None in got else got
        name = here[col].codes.get(codes)
        if name is None:
            return None
        names = there[col].codes
        return (
            codes
            if names.get(codes) == name
            else next((c for c, n in names.items() if n == name), None)
        )

    out: dict = {"table": tbl_id, "filters": {}}
    for col, codes in (src.get("filters") or {}).items():
        out["filters"][col] = same(col, codes)
    if src.get("item_id"):
        out["item_id"] = same("item_id", src["item_id"])
    return None if None in (*out["filters"].values(), out.get("item_id", "")) else out


def _one_sex_table(spec: dict, sex: str) -> dict:
    """한 성별만 센 표('…(여)')의 계산 방법: 성별 칸이 없어도 값이 그 성별의 것임을 남긴다.

    남기지 않으면 성별을 나누지 못한 전체 값으로 안내된다. 다른 성별에는 쓰지 않는다.
    """
    if any(sex in (s.get("by_sex") or {}) for s in spec["sources"]):
        return spec
    sources = [{**s, "by_sex": s.get("by_sex") or {sex: {}}} for s in spec["sources"]]
    return {**spec, "sources": sources, "fixed": {**(spec.get("fixed") or {}), "sex": sex}}


def _with_spec(parsed: dict, spec: dict) -> dict:
    q = {**parsed, "indicator": spec["name"], "unsupported": False, "dynamic_spec": spec}
    if elsewhere := spec.get("elsewhere"):
        q["regions"] = [r for r in q.get("regions") or [] if r not in elsewhere]
        if q.get("type") == "compare" and len(q["regions"]) == 1:
            q["type"] = "value"
    if spec["kind"] == "ratio" and q.get("type") == "composition":
        q["type"] = "value"
    if q.get("type") in (None, "other"):
        q["type"] = "value"
    if not q.get("year") and q.get("type") in dynamic_answer.LAST_YEAR_KINDS:
        try:
            q["year"] = lookup._years(spec["sources"][0])[1]
            q["year_filled"] = True
        except Exception:
            dynamic_schema.logger.exception("동적 지표 수록 기간 확인 실패")
    return q
