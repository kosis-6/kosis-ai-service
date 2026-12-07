from __future__ import annotations

import logging
import re
from typing import Any

from starlette.concurrency import run_in_threadpool

from app.core.stats_db import StatsNotLoadedError
from app.services.calculation.plans import plan_entry, plan_intake, plan_maker
from app.services.statistics import indicators
from app.services.table_binding.dynamic import dynamic_schema

logger = logging.getLogger(__name__)

KEY = "plan_binding_shadow"

FILTER_KEY = re.compile(r"c(\d+)_id")

BAND_LABEL = re.compile(r" \([^()]*\)$")

UNPICKED = "(안 고름)"


async def compare(
    question: str,
    parsed: dict,
    target: dict,
    res: dict | None,
    steps: list[dict],
    trace: dict,
) -> None:
    """기존 규칙이 고른 표 · 칸 옆에 B 가 같은 후보에서 고른 표 · 칸을 기록한다.

    답은 바꾸지 않는다. 기록은 trace["plan_binding_shadow"] 에 쌓고, B 가 실패하거나 예외가 나도
    질문 처리는 그대로 이어진다.

    Args:
        question: 표 칸으로 계산한 질문.
        parsed: 질문 조건.
        target: 통계표 찾기가 넘긴 지표 꾸러미 (span · candidates).
        res: 기존 규칙으로 낸 답. 못 냈으면 None.
        steps: 이번 계산에서 기존 규칙이 남긴 dynamic 단계들.
        trace: 처리 기록.
    """
    record: dict[str, Any] = {"question": question, "rule": rule_side(res, steps)}
    trace.setdefault(KEY, []).append(record)
    try:
        named = _named(target, parsed)
        record["target"] = {"span": named["span"], "dict": named["dict"]}
        plan = plan_intake.single_plan({"targets": [named], "parsed": parsed})
        if plan is None:
            record["b"] = {"status": "no_plan"}
            return
        b_trace: dict = {}
        result = await plan_maker.make_plan(plan, [named], parsed, question, b_trace)
        record["b"] = await run_in_threadpool(b_side, result)
        if scores := (b_trace.get("plan_binding") or {}).get("search_scores"):
            record["search"] = scores
        record.update(await run_in_threadpool(agreement, record["rule"], record["b"]))
    except Exception as e:
        logger.exception("B 표 · 칸 고르기 비교 실패")
        record["b"] = {"status": "error", "error": type(e).__name__}


def rule_side(res: dict | None, steps: list[dict]) -> dict:
    """기존 규칙이 값을 낸 표 · 칸. 못 냈으면 마지막으로 건너뛴 까닭.

    Args:
        res: 기존 규칙으로 낸 답.
        steps: 이번 계산의 dynamic 단계들.

    Returns:
        status 와 tbl_id · cells(칸 글) · value. 칸 고르기 LLM(cell_pick)이 정한 칸이면 by_llm.
    """
    out: dict[str, Any] = {"status": (res or {}).get("status")}
    done = [s for s in steps if s.get("status") == "ok" and s.get("tbl_id") and s.get("cells")]
    used = done[-1] if done else None
    if used:
        out.update(tbl_id=used["tbl_id"], cells=used["cells"])
        if used.get("forced"):
            out["by_llm"] = True
    elif skipped := [s["skip"] for s in steps if s.get("skip")]:
        out["skip"] = skipped[-1]
    value = ((res or {}).get("result") or {}).get("value")
    if value is not None:
        out["value"] = value
    return out


def b_side(result: dict) -> dict:
    """B 의 판정과 고른 표 · 칸.

    Args:
        result: plan_maker.make_plan 의 결과.

    Returns:
        status, route(사전 · 검색), 고른 tbl_id · item · filters, 기존 규칙과 같은 꼴의 칸
        글(cells). 못 하면 reason 과 detail.
    """
    out: dict[str, Any] = {"status": result.get("status")}
    if result.get("reason"):
        out["reason"] = result["reason"]
    if failed := result.get("failed"):
        out["detail"] = failed[0].get("detail")
    step = next(
        (s for s in (result.get("plan") or {}).get("steps") or [] if s.get("op") == "get"), None
    )
    if step is None:
        return out
    bind = step.get("bind") or {}
    out["route"] = bind.get("route")
    if bind.get("reason"):
        out["route_reason"] = bind["reason"]
    if step.get("population"):
        out["population"] = step["population"]
        if step.get("ages"):
            out["ages"] = step["ages"]
        return out
    if not step.get("table"):
        return out
    out.update(tbl_id=step["table"], item=step.get("item"), filters=step.get("filters") or {})
    if step.get("age_codes"):
        out["age_codes"] = step["age_codes"]
    out["cells"] = cell_text(step)
    return out


def cell_text(step: dict) -> str | None:
    """고른 칸을 기존 규칙의 칸 글과 같은 꼴로 적는다 ('분류 이름 칸 이름, …').

    지역 분류와 코드가 하나뿐인 분류는 적지 않는다. B 가 코드를 정하지 않은 분류는 '(안 고름)'.
    표 수치가 적재되지 않았으면 None.
    """
    try:
        dims, region_dim, _ = dynamic_schema.schema(step["table"])
    except StatsNotLoadedError:
        return None
    chosen: dict[int, Any] = {0: step.get("item")}
    for key, code in (step.get("filters") or {}).items():
        if m := FILTER_KEY.fullmatch(str(key)):
            chosen[int(m[1])] = code
    age_dim, age_codes = step.get("age_dim"), step.get("age_codes")
    if age_dim and age_codes:
        chosen[0 if age_dim == "item" else int(str(age_dim).lstrip("c"))] = age_codes
    parts = []
    for d in dims:
        if d.no == region_dim or len(d.codes) <= 1:
            continue
        code = chosen.get(d.no)
        if code is None:
            parts.append(f"{d.name} {UNPICKED}")
            continue
        codes = code if isinstance(code, list) else [code]
        parts.append(f"{d.name} {' + '.join(d.codes.get(str(c), str(c)) for c in codes)}")
    return ", ".join(parts)


def agreement(rule: dict, b: dict) -> dict:
    """두 쪽이 같은 표와 칸을 골랐는지.

    칸은 칸 글을 분류마다 나눠 견준다. 기존 규칙의 글에서 지역 분류와 연령 구간 이름 꼬리
    ('(20대)')는 뺀다. B 가 정하지 않은 분류는 양쪽에서 빼고 b_unpicked 에 따로 적는다.

    Returns:
        same_table, same_cells, b_unpicked(B 가 정하지 않은 분류 이름). 한쪽이라도 표를 못
        골랐으면 same_table · same_cells 는 None.
    """
    if not (rule.get("tbl_id") and b.get("tbl_id")):
        return {"same_table": None, "same_cells": None}
    if rule["tbl_id"] != b["tbl_id"]:
        return {"same_table": False, "same_cells": False}
    if rule.get("cells") is None or b.get("cells") is None:
        return {"same_table": True, "same_cells": None}
    try:
        dims, region_dim, _ = dynamic_schema.schema(b["tbl_id"])
    except StatsNotLoadedError:
        return {"same_table": True, "same_cells": None}
    region = next((d.name for d in dims if d.no == region_dim), None)
    unpicked = [
        p.removesuffix(UNPICKED).strip() for p in b["cells"].split(", ") if p.endswith(UNPICKED)
    ]
    skip = [n for n in (region, *unpicked) if n]

    def split(text: str) -> set[str]:
        parts = (p.strip() for p in text.split(", "))
        kept = (p for p in parts if p and not any(p.startswith(f"{n} ") for n in skip))
        return {BAND_LABEL.sub("", p) for p in kept}

    out = {"same_table": True, "same_cells": split(rule["cells"]) == split(b["cells"])}
    if unpicked:
        out["b_unpicked"] = unpicked
    return out


def _named(target: dict, parsed: dict) -> dict:
    """지표 꾸러미에 이름과 사전 이름을 채운다. 이름이 없으면 질문 조건의 지표 이름을 쓴다.

    사전 지표로 나눌 수 없는 조건이 붙은 질문이면 B 의 연결 경로(plan_entry)처럼 사전 이름을
    비우고 질문 문장을 이름으로 쓴다.
    """
    if plan_entry.unsplit_condition(parsed):
        return {**target, "span": target.get("span") or target.get("question"), "dict": None}
    span = target.get("span") or parsed.get("indicator") or target.get("question")
    sp = None if target.get("dict") or not span else indicators.spec(str(span))
    return {**target, "span": span, "dict": target.get("dict") or (sp["name"] if sp else None)}
