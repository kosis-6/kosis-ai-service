from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from app.core.stats_db import StatsNotLoadedError
from app.prompts import plan_binding as prompt
from app.services.calculation.plans import plan_check
from app.services.llm import llm_calls, search_llm
from app.services.retrieval import table_guide
from app.services.statistics import lookup
from app.services.table_binding.dynamic import dynamic_schema

MODEL = "HCX-007"


MAX_TOKENS = 400

BARE_DIM = re.compile(r"[cC](\d+)")

FILTER_KEY = re.compile(r"c(\d+)_id")


MAX_CODES = 30


ATTEMPTS = 2


WORD = re.compile(r"[가-힣A-Za-z0-9]{2,}")


@dataclass
class Card:
    """LLM 에게 보일 후보 통계표 하나."""

    tbl_id: str
    name: str
    years: tuple[Any, Any]
    score: Any
    level: str
    region_dim: int | None
    dims: list[dynamic_schema.Dim]


def cards(candidates: list[dict], limit: int = table_guide.MAX_CANDIDATES) -> list[Card]:
    """검색 후보를 칸 · 분류가 담긴 카드로 바꾼다. 수치가 적재되지 않은 표는 뺀다."""
    out = []
    for c in candidates[:limit]:
        try:
            dims, region_dim, level = dynamic_schema.schema(c["tbl_id"])
        except StatsNotLoadedError:
            continue
        years = (c.get("start_year"), c.get("end_year"))
        out.append(Card(c["tbl_id"], c.get("tbl_nm") or "", years, c.get("score"), level,
                        region_dim, dims))  # fmt: skip
    return out


def usable(loaded: list[Card], step: dict, parsed: dict) -> tuple[list[Card], list[list[str]], str]:
    """get 단계가 묻는 지역 단위와 연도가 있는 카드만 남긴다.

    LLM 에게 보이기 전에 걸러, 조건을 지원하지 않는 표를 고르고 다시 묻는 일이 없게 한다.

    Returns:
        남은 카드, 뺀 표와 까닭, 남은 카드가 없을 때의 못 하는 까닭.
    """
    asked = plan_check.asked_level(step, parsed)
    kept, dropped = [], []
    level_ok = False
    for c in loaded:
        if lookup.LEVELS.get(c.level, 0) < lookup.LEVELS.get(asked, 0):
            dropped.append([c.tbl_id, f"{c.level} 단위까지만 있음 ({asked} 물음)"])
            continue
        level_ok = True
        if outside := plan_check.years_outside(step, *c.years):
            lo, hi = c.years
            dropped.append([c.tbl_id, f"{lo}~{hi}년만 있음 ({', '.join(outside)} 물음)"])
            continue
        kept.append(c)
    if kept:
        return kept, dropped, ""
    if not loaded:
        return [], dropped, "no_table"
    return [], dropped, "period_unsupported" if level_ok else "category_unsupported"


def _candidate(card: Card) -> dict:
    lo, hi = card.years
    return {"tbl_id": card.tbl_id, "start_year": lo, "end_year": hi}


def card_text(rank: int, card: Card, words: set[str], ages: list | None) -> str:
    """카드를 LLM 에게 보일 글로 적는다.

    지역 분류는 코드 없이 단위만, 연령 분류는 물은 구간(없으면 합계)만, 나머지 분류는 합계와 질문
    낱말에 맞는 코드부터 MAX_CODES 개까지 적는다.
    """
    lo, hi = card.years
    lines = [f"[후보 {rank}] {card.tbl_id} · {card.name} · {lo}~{hi} · 점수 {card.score}"]
    for d in card.dims:
        if d.no == card.region_dim:
            lines.append(f"  분류{d.no} 지역: {card.level} 단위")
            continue
        codes = _age_codes(d, ages) if d.no and d.is_age() else _codes(d, words)
        shown = " · ".join(f"{c} {n}" for c, n in codes)
        more = f" (모두 {len(d.codes)}개)" if len(codes) < len(d.codes) else ""
        lines.append(f"  분류{d.no} ({d.col}) {d.name}: {shown}{more}")
    return "\n".join(lines)


def _codes(d: dynamic_schema.Dim, words: set[str]) -> list[tuple[str, str]]:
    total = d.total()
    said = [c for c, n in d.codes.items() if c != total and any(w in n for w in words)]
    order = [*([total] if total else []), *said, *(c for c in d.codes if c != total)]
    seen: dict[str, None] = dict.fromkeys(order)
    return [(c, d.codes[c]) for c in list(seen)[:MAX_CODES]]


def _age_codes(d: dynamic_schema.Dim, ages: list | None) -> list[tuple[str, str]]:
    total = d.total()
    if not ages:
        return [(total, d.codes[total])] if total else list(d.codes.items())[:MAX_CODES]
    return [(c, d.codes[c]) for c in plan_check.band_codes(d, ages)][:MAX_CODES]


def user_text(question: str, step: dict, target: dict, parsed: dict, shown: list[Card]) -> str:
    regions = step.get("regions", "all")
    where = _where(regions)
    ages = parsed.get("ages")
    cond = [
        f"지역 {where} ({parsed.get('level') or '시도'} 단위)",
        f"연도 {', '.join(str(y) for y in step.get('years') or ['latest'])}",
        f"성별 {step.get('sex') or parsed.get('sex') or '계'}",
        *([f"연령 {ages[0][0]}~{ages[0][1] or ''}세"] if ages else []),
    ]
    words = set(WORD.findall(f"{target.get('span') or ''} {question}"))
    lines = [
        f"질문: {question}",
        f"가져올 지표: {target.get('span') or target.get('question') or ''}",
        f"조건: {' / '.join(cond)}",
        "",
        *(card_text(i + 1, c, words, ages) for i, c in enumerate(shown)),
    ]
    return "\n".join(lines)


def _where(regions: Any) -> str:
    if regions == "all":
        return "모든 지역"
    if isinstance(regions, list):
        return ", ".join(regions)
    return "앞 단계 지역"


@llm_calls.staged("plan_binding")
async def _ask(text: str) -> dict | None:
    result, _ = await search_llm.ask_json(MODEL, prompt.SYSTEM, text, prompt.SCHEMA, MAX_TOKENS)
    try:
        out = json.loads(result.content)
    except (TypeError, ValueError):
        return None
    return out if isinstance(out, dict) else None


async def bind_search(
    plan: dict, targets: list[dict], parsed: dict, question: str
) -> tuple[dict, list[dict]]:
    """사전으로 못 채운 get 단계의 표와 칸을 검색 후보에서 LLM 이 고르게 한다.

    bind_plan 이 검색으로 넘긴 단계만 본다. LLM 이 고른 값은 plan_check 로 검사해 통과한 것만
    적는다.

    Args:
        plan: bind_plan 을 거친 계획.
        targets: 지표 꾸러미 (span · candidates).
        parsed: 질문 조건.
        question: 사용자 질문.

    Returns:
        표를 채운 새 계획과 LLM 을 부른 단계마다의 기록 (후보 점수 · LLM 답 · 검사 결과 · 고른 표 ·
        까닭).
    """
    steps = [dict(s) for s in plan.get("steps") or []]
    log = []
    for i, s in enumerate(steps):
        if s.get("op") != "get" or (s.get("bind") or {}).get("route") != "search":
            continue
        ind = s.get("indicator")
        target = targets[ind] if isinstance(ind, int) and 0 <= ind < len(targets) else {}
        loaded = cards(target.get("candidates") or [])
        shown, dropped, reason = usable(loaded, s, parsed)
        record = {"step": i, "candidates": [[c.tbl_id, c.score] for c in loaded]}
        if dropped:
            record["dropped"] = dropped
        log.append(record)
        bind = {**s["bind"], "route": "search_llm"}
        s["bind"] = bind
        if not shown:
            bind["cannot"] = record["cannot"] = reason
            continue
        target = {**target, "candidates": [_candidate(c) for c in shown]}
        await _pick(s, target, parsed, user_text(question, s, target, parsed, shown), record)
    return {**plan, "steps": steps}, log


def cell_unit(picked: dict) -> str | None:
    """고른 표 · 칸 · 필터 값의 단위 (DB 에 적힌 단위, 없으면 칸 이름 끝 괄호). 모르면 None."""
    cells = {}
    for k, v in (picked.get("filters") or {}).items():
        if m := FILTER_KEY.fullmatch(str(k)):
            cells[int(m.group(1))] = [str(c) for c in plan_check.codes_of(v)]
    first = plan_check.codes_of(picked["item"])[0]
    try:
        unit, _ = dynamic_schema._unit(picked["table"], first, cells or None)
    except StatsNotLoadedError:
        return None
    return unit or None


def item_name(picked: dict) -> str | None:
    """고른 칸의 이름 (이름표가 끝내 비었을 때 쓴다).

    끝의 단위 괄호는 뺀다. 칸이 여럿이면 ' · '로 잇는다.
    """
    try:
        dims = dynamic_schema.schema(picked["table"])[0]
    except StatsNotLoadedError:
        return None
    names = [dims[0].codes.get(str(c)) for c in plan_check.codes_of(picked["item"])] if dims else []
    if not names or not all(names):
        return None
    return " · ".join(re.sub(r"\s*\([^)]*\)\s*$", "", n) or n for n in names)


def item_codes(item: Any) -> Any:
    """LLM 이 고른 칸. 목록이면 겹친 코드를 빼고, 하나만 남으면 코드 하나로 돌려준다."""
    if not isinstance(item, list):
        return item
    codes = list(dict.fromkeys(str(c) for c in item))
    return codes[0] if len(codes) == 1 else codes


def filter_keys(filters: dict) -> dict:
    """LLM 이 분류 이름을 줄여 적은 것을 바로잡는다 (c2 · C2 → c2_id). 다른 이름은 그대로 둔다."""
    out = {}
    for k, v in filters.items():
        m = BARE_DIM.fullmatch(str(k).strip())
        out[f"c{m.group(1)}_id" if m else k] = item_codes(v)
    return out


async def _pick(s: dict, target: dict, parsed: dict, text: str, record: dict) -> None:
    """LLM 이 고른 표 · 칸을 검사해 맞으면 단계에 채운다.

    LLM 이 잘못 적은 것(후보 밖 표 · 없는 칸 · 없는 코드)만 틀렸으면 틀린 점을 알려 한 번 더 묻는다.
    지역 단위 · 기간은 usable 이 미리 걸렀으므로 걸리면 다시 묻지 않고 까닭을 남긴다.
    """
    bind = s["bind"]
    for attempt in range(ATTEMPTS):
        raw = await _ask(text)
        record.setdefault("raw", []).append(raw)
        if raw is None:
            bind["error"] = record["error"] = "not_json"
            return
        if raw.get("cannot") in prompt.CANNOT:
            bind["cannot"] = record["cannot"] = raw["cannot"]
            return
        if not (raw.get("table") and raw.get("item")):
            bind["error"] = record["error"] = "no_pick"
            return
        filters = filter_keys(raw.get("filters") or {})
        picked = {"table": raw["table"], "item": item_codes(raw["item"]), "filters": filters}
        problems = plan_check.check_step({**s, **picked}, target, parsed)
        record.setdefault("checks", []).append(problems)
        if not problems:
            s.update(
                table=picked["table"],
                item=picked["item"],
                label=s.get("label") or target.get("span") or item_name(picked),
            )
            if filters:
                s["filters"] = filters
            if not s.get("unit") and (unit := cell_unit(picked)):
                s["unit"] = unit
            record["picked"] = {"table": picked["table"], "item": picked["item"]}
            return
        if not (plan_check.retryable(problems) and attempt + 1 < ATTEMPTS):
            break
        why = " · ".join(p["why"] for p in problems)
        text = f"{text}\n\n앞서 낸 답의 틀린 점 (고쳐서 다시 낸다): {why}"
    bind["cannot"] = record["cannot"] = plan_check.reason_of(problems)
    bind["problems"] = [p["why"] for p in problems]
