from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from app.core.stats_db import StatsNotLoadedError
from app.prompts import plan_binding as prompt
from app.services.llm import llm_calls, search_llm
from app.services.retrieval import table_guide
from app.services.statistics import lookup
from app.services.table_binding.dynamic import dynamic_schema

MODEL = "HCX-007"


MAX_TOKENS = 400


MAX_CODES = 30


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
    lo, hi = ages[0]
    inside = []
    for c, n in d.codes.items():
        band = lookup.parse_age(n)
        if band and band[0] >= lo and band[1] is not None and (hi is None or band[1] <= hi):
            inside.append((c, n))
    return inside[:MAX_CODES]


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

    bind_plan 이 검색으로 넘긴 단계만 본다. LLM 이 고른 값은 검사하지 않고 그대로 적으므로, 쓰기
    전에 계획 검사를 거쳐야 한다.

    Args:
        plan: bind_plan 을 거친 계획.
        targets: 지표 꾸러미 (span · candidates).
        parsed: 질문 조건.
        question: 사용자 질문.

    Returns:
        표를 채운 새 계획과 LLM 을 부른 단계마다의 기록 (후보 점수 · 고른 표 · 까닭).
    """
    steps = [dict(s) for s in plan.get("steps") or []]
    log = []
    for i, s in enumerate(steps):
        if s.get("op") != "get" or (s.get("bind") or {}).get("route") != "search":
            continue
        ind = s.get("indicator")
        target = targets[ind] if isinstance(ind, int) and 0 <= ind < len(targets) else {}
        shown = cards(target.get("candidates") or [])
        record = {"step": i, "candidates": [[c.tbl_id, c.score] for c in shown]}
        log.append(record)
        bind = {**s["bind"], "route": "search_llm"}
        s["bind"] = bind
        if not shown:
            bind["cannot"] = record["cannot"] = "no_table"
            continue
        raw = await _ask(user_text(question, s, target, parsed, shown))
        record["raw"] = raw
        if raw is None:
            bind["error"] = record["error"] = "not_json"
        elif raw.get("cannot") in prompt.CANNOT:
            bind["cannot"] = record["cannot"] = raw["cannot"]
        elif raw.get("table") and raw.get("item"):
            s.update(table=raw["table"], item=raw["item"], label=target.get("span"))
            if raw.get("filters"):
                s["filters"] = dict(raw["filters"])
            record["picked"] = {"table": raw["table"], "item": raw["item"]}
        else:
            bind["error"] = record["error"] = "no_pick"
    return {**plan, "steps": steps}, log
