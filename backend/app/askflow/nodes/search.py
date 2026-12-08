import asyncio
import copy
import os
import tomllib
from functools import cache
from pathlib import Path
from typing import Any

from app.askflow import embed, prompts
from app.askflow.llm import chat_json
from app.askflow.state import AskState
from app.services import search_rules
from app.services.retrieval import search as core
from app.services.retrieval import slots as slot_parser
from app.services.retrieval import vector_search

TOP_K = 10
DENSE_ADD = int(os.environ.get("ASKFLOW_SEARCH_DENSE_ADD", "10"))
RULES_OFF: tuple[str, ...] = ()
SLOT_MODE = os.environ.get("ASKFLOW_SEARCH_SLOTS", "new")
INGREDIENT = os.environ.get("ASKFLOW_SEARCH_INGREDIENT", "0") == "1"
DICT = os.environ.get("ASKFLOW_SEARCH_DICT", "0") == "1"
INGREDIENT_ADD = 5
NOTES = Path(__file__).resolve().parents[3] / "config" / "catalog_notes.toml"
EMBED_WAITS = (0.0, 2.0, 5.0)
DEGRADED_NOTICE = "표 검색의 일부(의미 검색)가 실패해 찾은 표가 정확하지 않을 수 있습니다."
SCHEMA = {
    "type": "object",
    "properties": {
        "topic": {"type": "string"},
        "search_query": {"type": "string"},
        "target": {"type": ["string", "null"]},
        "spouse": {"type": ["string", "null"]},
        "exclude": {"type": "array", "items": {"type": "string"}},
        "conditions": {
            "type": "object",
            "properties": {
                "classes": {"type": "array", "items": {"type": "string"}},
                "items": {"type": "array", "items": {"type": "string"}},
                "sex": {"type": ["string", "null"]},
                "region": {"type": ["string", "null"]},
                "region_level": {"type": ["string", "null"]},
                "year": {"type": ["integer", "null"]},
                "year_end": {"type": ["integer", "null"]},
            },
        },
        "query_type": {"type": "string"},
    },
    "required": ["topic", "search_query", "exclude", "conditions", "query_type"],
}


@cache
def indicators() -> dict[str, list[str]]:
    """공식 지표 사전: 지표 이름 → [실제 값 표 …, 추계 표] (사전에 적힌 순서, 중복 없이)."""
    data = tomllib.loads(NOTES.read_text(encoding="utf-8"))
    out = {}
    for x in data.get("indicators") or []:
        ids = [s.get("table") for s in x.get("sources") or []]
        ids.append((x.get("projection") or {}).get("table"))
        out[x["name"]] = list(dict.fromkeys(t for t in ids if t))
    return out


@cache
def indicator_lines() -> str:
    data = tomllib.loads(NOTES.read_text(encoding="utf-8"))
    return "\n".join(
        f"- {x['name']}" + (f" (별칭: {', '.join(x['aliases'])})" if x.get("aliases") else "")
        for x in data.get("indicators") or []
    )


def slots_prompt(ingredient: bool = INGREDIENT, use_dict: bool = DICT) -> tuple[str, dict]:
    """검색 조건 프롬프트 · 출력 틀 (스위치에 따라 칸을 더함)."""
    text, schema = prompts.load("search_slots"), copy.deepcopy(SCHEMA)
    if ingredient:
        text += "\n" + prompts.load("search_slots_ingredient")
        schema["properties"]["ingredient_query"] = {"type": ["string", "null"]}
    if use_dict:
        text += "\n" + prompts.load("search_slots_dict").replace("{indicators}", indicator_lines())
        schema["properties"]["indicator"] = {"type": ["string", "null"]}
    return text, schema


def extra_candidates(
    tables: list[dict],
    have: set[str],
    ingredient_dense: list[float] | None,
    indicator: str | None,
) -> list[dict]:
    """사전 표(나) → 재료 검색어 임베딩 상위(가) 순서로, 이미 후보에 있는 표는 빼고."""
    by_id = {t["tbl_id"]: t for t in tables}
    out: list[dict] = []

    def add(tid: str, via: str, dense: float | None = None) -> None:
        if tid in by_id and tid not in have:
            have.add(tid)
            t = by_id[tid]
            out.append({"tbl_id": tid, "table_name": t.get("table_name") or t.get("name"),
                        "score": None, "keyword": None, "dense": dense, "via": via})  # fmt: skip

    for tid in indicators().get(indicator or "", []):
        add(tid, "dict")
    if ingredient_dense is not None:
        top = sorted(range(len(tables)), key=lambda i: -ingredient_dense[i])
        n = 0
        for i in top:
            if n >= INGREDIENT_ADD:
                break
            if tables[i]["tbl_id"] not in have:
                add(tables[i]["tbl_id"], "ingredient", round(ingredient_dense[i], 3))
                n += 1
    return out


async def _legacy_slots(question: str):
    """D: 기존 질문 이해(slots.extract = 팀 프롬프트 + 보정). 검색 순위에만 쓴다."""
    from app.askflow.llm import LLMResult

    slots = await slot_parser.extract(question, {})
    return slots, LLMResult({}, "legacy-slots")


async def _embed(text: str):
    """(벡터, 어디서). bge-m3 서버 → HCX, 둘 다 안 되면 잠시 뒤 다시."""
    for wait in EMBED_WAITS:
        if wait:
            await asyncio.sleep(wait)
        vec, where = await embed.embed(text)
        if vec is not None:
            return vec, where
    return None, "none"


def _dense_extra(tables: list[dict], dense: list[float], have: set[str]) -> list[dict]:
    """임베딩만의 상위 DENSE_ADD 개 중 이미 후보에 없는 표 (순위 점수는 없음, via=dense)."""
    top = sorted(range(len(tables)), key=lambda i: -dense[i])[:DENSE_ADD]
    return [
        {
            "tbl_id": tables[i]["tbl_id"],
            "table_name": tables[i].get("table_name") or tables[i].get("name"),
            "score": None,
            "keyword": None,
            "dense": round(dense[i], 3),
            "via": "dense",
        }
        for i in top
        if tables[i]["tbl_id"] not in have
    ]


async def search(state: AskState) -> dict[str, Any]:
    question = state["route"]["question_full"]
    asked = asyncio.create_task(_embed(question))
    try:
        if SLOT_MODE == "legacy":
            slots, res = await _legacy_slots(question)
        else:
            system, schema = slots_prompt(INGREDIENT, DICT)
            res = await chat_json(system, question, schema, effort="off")
            slots = slot_parser.normalize(question, res.data)
            slots["exclude"] = list(slots.get("llm_exclude") or [])
            slots["fixes"] = []
            if res.data.get("spouse") in ("외국인 아내", "외국인 남편"):
                slots["spouse"] = res.data["spouse"]
    except BaseException:
        asked.cancel()
        raise
    rewrite = (slots.get("search_query") or "").strip()

    got = [await asked]
    if rewrite and rewrite != question:
        got.append(await _embed(rewrite))
    vecs = [v for v, _ in got]
    embedded_by = sorted({w for _, w in got})
    tables = await core.load_tables()
    matrix = core._vectors
    dense = None
    if matrix is not None and len(matrix) == len(tables) and any(v is not None for v in vecs):
        scored = [vector_search.scores(matrix, v) for v in vecs if v is not None]
        dense = [sum(col) / len(scored) for col in zip(*scored, strict=True)]
    degraded = dense is None

    def _find() -> dict[str, Any]:
        with search_rules.disabled((*RULES_OFF, "dictionary", "synonym_expansion")):
            return core.find(tables, copy.deepcopy(slots), False, dense, scope_by_llm=True)

    found = await asyncio.to_thread(_find)

    candidates = [
        {k: c[k] for k in ("tbl_id", "table_name", "score", "keyword", "dense")}
        for c in (found.get("candidates") or [])[:TOP_K]
    ]
    ingredient = (res.data.get("ingredient_query") or "").strip() if INGREDIENT else ""
    ing_dense = None
    if ingredient and matrix is not None and len(matrix) == len(tables):
        vec, _ = await _embed(ingredient)
        ing_dense = vector_search.scores(matrix, vec) if vec is not None else None
    indicator = res.data.get("indicator") if DICT else None
    candidates += extra_candidates(tables, {c["tbl_id"] for c in candidates}, ing_dense, indicator)
    if DENSE_ADD and dense is not None:
        candidates += _dense_extra(tables, dense, {c["tbl_id"] for c in candidates})
    out = {
        "candidates": candidates,
        "rewrite": rewrite,
        "slots": slots,
        "status": found.get("status"),
        "degraded": degraded,
        "embedded_by": embedded_by,
        "ingredient_query": ingredient or None,
        "indicator": indicator,
    }
    notices = [*state.get("notices", []), *res.notices] + ([DEGRADED_NOTICE] if degraded else [])
    return {
        "search": out,
        "notices": notices,
        "trace": [
            *state.get("trace", []),
            {
                "node": "search",
                "model": res.model,
                "rewrite": rewrite,
                "degraded": degraded,
                "embedded_by": embedded_by,
                "top": [c["tbl_id"] for c in candidates],
            },
        ],
    }
