"""검색 노드: 질문을 검색 조건으로 바꾸고(LLM) 표 2,585개의 순위를 매긴다(기존 검색 순위 계산).

기존 검색에서 가져다 쓰는 것 (docs/기존검색코드_검증_2026-12-04 로 검증):
  - slots.normalize: LLM 출력 → 검색 조건 칸 (보정 correct 는 부르지 않음)
  - search.load_tables · search.find: 임베딩 + 낱말 점수 + 조건 검사로 순위
  - vector_search.scores: 표 벡터 유사도 (질문 임베딩은 askflow/embed: bge-m3 서버, 안 되면 HCX)
바꾼 것:
  - 사전 펼치기 끔(synonyms 표를 비움). 검색 점수의 글자 규칙은 그대로 둠(세진 12/04)
  - LLM 제외어(llm_exclude)를 검색이 읽는 exclude 칸으로 이어 줌 (보정 없이 쓰면 사라지던 것)
  - 조건 dict 는 복사해서 넘김 (find 가 제자리에서 고침)
  - 임베딩 실패를 숨기지 않음: 다시 시도 뒤에도 실패하면 degraded 로 표시하고 주의 문구
  - 임베딩 점수는 표 목록과 같은 순간의 벡터로 바로 계산 (목록을 다시 읽어 순서가 밀리는 일 방지)
  - 되묻기 · 범위 밖 판단은 하지 않음 (갈래 나누기 · 표 고르기가 맡음):
    allow_clarify=False, scope_by_llm=True
"""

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
# S1 (12/05 실험): 기존 순위 상위 10개 뒤에, 임베딩만의 상위 N개 중 빠진 표를 더한다.
# 기존 점수의 글자 맞추기가 뜻이 맞는 표를 밀어내는 경우를 표 고르기가 보게. 0이면 끔
# (개발셋: 골든 표가 후보에 75.6→82.8%, 답할 수 있는 표 +10문항)
DENSE_ADD = int(os.environ.get("ASKFLOW_SEARCH_DENSE_ADD", "10"))  # 세진 12/05: 켬
# 검색 단계의 글자 규칙은 손대지 않고 그대로 켠다 (세진 12/04). 측정 때만 끌 수 있게 남김
RULES_OFF: tuple[str, ...] = ()
# 질문 이해 방식: new = 새 프롬프트(보정 없음)
#   legacy = 기존 방식 D (팀 질문 이해 프롬프트 + 보정 correct)
# 세진(12/05): 검색 단계에서 새 방식이 D만 못하면 D를 유지.
# 어느 쪽이든 검색 순위에만 쓰고 계획 노드로는 넘기지 않는다.
SLOT_MODE = os.environ.get("ASKFLOW_SEARCH_SLOTS", "new")
# 12/07 실험 (세진): 계산으로 만드는 지표(고령인구 비율 등)는 표 이름에 지표 이름이 없어
# 실제 값 표가 후보에 못 들어옴 — 낱말도 안 겹치고 임베딩도 수백 위.
# 가 INGREDIENT: 검색 조건 LLM 이 '재료 검색어'(예: 시도별 연령별 주민등록인구)도 쓰고,
#   그 임베딩 상위 표를 더함
# 나 DICT: 검색 조건 LLM 이 공식 지표 사전(config/catalog_notes.toml) 70개 중 지표를 고르면,
#   사전에 적힌 실제 값 표 · 추계 표를 더함 (고르기는 LLM, 코드는 사전의 표 목록을 붙이기만)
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
    """공식 지표 사전: 지표 이름 → [실제 값 표 …, 추계 표] (사전에 적힌 순서, 중복 없이)"""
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
    """검색 조건 프롬프트 · 출력 틀 (스위치에 따라 칸을 더함)"""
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
    """사전 표(나) → 재료 검색어 임베딩 상위(가) 순서로, 이미 후보에 있는 표는 빼고"""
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
    """(벡터, 어디서). bge-m3 서버 → HCX, 둘 다 안 되면 잠시 뒤 다시"""
    for wait in EMBED_WAITS:
        if wait:
            await asyncio.sleep(wait)
        vec, where = await embed.embed(text)
        if vec is not None:
            return vec, where
    return None, "none"


def _dense_extra(tables: list[dict], dense: list[float], have: set[str]) -> list[dict]:
    """임베딩만의 상위 DENSE_ADD 개 중 이미 후보에 없는 표 (순위 점수는 없음, via=dense)"""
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
    # 질문 임베딩은 검색어 LLM 결과가 필요 없으므로 LLM 과 동시에 (12/07)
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
            if res.data.get("spouse") in ("외국인 아내", "외국인 남편"):  # 검색 조건 검사가 읽는 칸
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
    matrix = core._vectors  # 같은 순간의 표 목록 · 벡터
    dense = None
    if matrix is not None and len(matrix) == len(tables) and any(v is not None for v in vecs):
        scored = [vector_search.scores(matrix, v) for v in vecs if v is not None]
        dense = [sum(col) / len(scored) for col in zip(*scored, strict=True)]
    degraded = dense is None

    def _find() -> dict[str, Any]:
        # 사전은 끈다: 검색어 동의어 펼치기 · 검사의 사전 통과 (요청마다 끄는 규칙 — 다른 요청 ·
        # 옛 경로에는 영향 없음). 검색 점수 계산은 1초 넘게 걸리는 동기 계산이라 스레드에서 —
        # 이벤트 루프를 막아 다른 사용자 요청까지 멈추던 것 (12/07 세진). 예전에는 synonyms.load 를
        # 프로세스 전체에서 바꿔치기해 루프 안에서만 돌릴 수 있었다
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
