from __future__ import annotations

import json
import re
from datetime import date
from importlib import import_module
from typing import Any

from app.agent.planning import plan_grounding, plan_operands
from app.prompts.plan import SCHEMA
from app.prompts.plan import SYSTEM as SYSTEM
from app.prompts.plan import SYSTEM_GEMMA as SYSTEM_GEMMA
from app.services.llm import llm_calls, search_llm

MODEL = "HCX-007"


MAX_TOKENS = 512


Plan = dict[str, Any]


# 지표 한 칸의 내용 (계획 → 꾸러미 → 재계획으로 그대로 옮기는 칸)
IND_KEYS = ("span", "search", "dict", "scope", "role", "override", "no_inherit")


@llm_calls.staged("plan")
async def call(question: str) -> Plan:
    result, _ = await search_llm.ask_json(
        MODEL, lambda llm: SYSTEM_GEMMA if llm == "gemma" else SYSTEM, question, SCHEMA, MAX_TOKENS
    )
    return parse(result.content)


def parse(content: str) -> Plan:
    try:
        p = json.loads(content)
    except (TypeError, ValueError):
        p = None
    if not isinstance(p, dict):
        p = {"_raw": content}
    if not isinstance(p.get("shared"), dict):
        p["shared"] = {}
    inds = p.get("indicators")
    p["indicators"] = [i for i in inds if isinstance(i, dict)] if isinstance(inds, list) else []
    if not isinstance(p.get("combine"), dict):
        p["combine"] = {"op": "none"}
    return p


def correct(question: str, p: Plan, today: date | None = None) -> Plan:
    p["_dropped"] = plan_grounding.ground_plan(question, p)
    p["_fixed"] = plan_grounding.fix_periods_and_level(
        question, p, today
    ) + plan_grounding.fix_indicators(question, p)
    p["_fixed"] += plan_operands.merge_sexes(question, p)
    p["_fixed"] += plan_operands.merge_same_measure(question, p) + plan_operands.count_within_whole(
        question, p
    )
    plan_operands.fill_dict(p)
    return p


CONDITION_KEYS = ("region_level", "year_from", "year_to", "sex", "age")


def merged_conditions(
    shared: dict[str, Any] | None,
    override: dict[str, Any] | None,
    no_inherit: tuple[str, ...] | list[str] = (),
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k in CONDITION_KEYS:
        for src in (override or {}, {} if k in no_inherit else (shared or {})):
            v = src.get(k)
            if v not in (None, "", "없음", 0):
                out[k] = v
                break
    return out


def render(ind: dict[str, Any], cond: dict[str, Any]) -> str:
    parts: list[str] = []
    year_from, year_to = cond.get("year_from"), cond.get("year_to")
    if year_from and year_to and year_from != year_to:
        parts.append(f"{year_from}~{year_to}년")
    elif year_from or year_to:
        parts.append(f"{year_from or year_to}년")
    text = ind["search"]
    if cond.get("region_level") and not re.search(r"시도|시군구|읍면동|구별|군별", text):
        parts.append(f"{cond['region_level']}별")
    if cond.get("age") and cond["age"] not in text:
        parts.append(cond["age"])
    if cond.get("sex") in ("남", "여") and not re.search("남|여", text):
        parts.append("남자" if cond["sex"] == "남" else "여자")
    elif cond.get("sex") == "남녀" and "성별" not in text:
        parts.append("성별")
    return " ".join([*parts, text])


_MOVED = {
    "NOT_POPULATION": "app.agent.planning.plan_grounding",
    "_bare_span": "app.agent.planning.plan_operands",
    "count_within_whole": "app.agent.planning.plan_operands",
    "dict_name": "app.agent.planning.plan_operands",
    "explicit_operand_years": "app.agent.planning.plan_operands",
    "fix_indicators": "app.agent.planning.plan_grounding",
    "fix_periods_and_level": "app.agent.planning.plan_grounding",
    "ground_plan": "app.agent.planning.plan_grounding",
    "merge_same_measure": "app.agent.planning.plan_operands",
    "merge_sexes": "app.agent.planning.plan_operands",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
