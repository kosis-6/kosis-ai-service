"""통합 대화 계층 (exp/integrated-1206): 대화 계층 + askflow 엔진(갈래 나누기 없음).

한 턴의 흐름 (12/06 구조 바꿈):
1. 갈래 고르기(router): Jev 가 인사 · 잡담 / 거절 / 표 안내 / 개념 · 정의 / 통계 수치와,
   앞 대화가 있으면
   새 질문 · 이어 묻기 · 되묻기 답을 고른다. Jev 를 못 쓰면 같은 질문을 Qwen 이 고른다.
2. 통계 수치 갈래만 조회 담당(Qwen)이 지역 확인(resolve_region) · 질문 정리 · 엔진 호출 ·
   combine 을 한다.
   조회 담당은 답을 쓰지 않고 done(다 모음) · ask(되물을 것)로 끝낸다.
   개념 · 정의는 지표 사전(코드), 표 안내는 엔진의 검색 · 표 고르기까지만.
3. 답 쓰기(Sonnet)가 사용자 말 · 정리한 질문 · 엔진 결과 · combine 결과를 받아
   모든 갈래의 답을 쓴다.
   숫자 대조(코드): 근거에 없는 숫자가 있으면 이유를 붙여 한 번 다시,
   그래도면 엔진 결과로 만든 정형 문장.

숫자는 엔진(계산 노드)과 combine(코드)에서만 나온다. 지역 이름은 resolve_region 이 준 공식 이름만
엔진에 넘긴다 (지역 대조).

복합 질문은 나눈다 (12/06 결정, 통째로 넘기는 방식과 비교 실험 뒤): 조회 담당이 통계
하나씩 엔진을 부르고, 결과끼리 계산은 combine(코드)으로,
앞 결과가 다음 질문을 정하면 단계를 이어 간다.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from datetime import date
from typing import Any
from uuid import uuid4

import httpx

from app.agent import basis, chart_tool, easter, regions, router
from app.agent import combine as combine_tool
from app.askflow import engine, follow, llm, provenance, respond
from app.askflow.nodes import plan as askflow_plan
from app.prompts import integrated as prompt
from app.services import llm_json, progress

logger = logging.getLogger(__name__)

WRITER_MODEL = os.environ.get("ASKFLOW_CLAUDE_MODEL") or llm.CLAUDE_MODEL
WRITER_TOKENS = 4000
MAX_STEPS = 8
MAX_CALLS = 12
TOOL_CONCURRENCY = 3
HISTORY_TURNS = 6
ANSWER_CHARS = 600
MAX_TOKENS = 2000
SESSIONS_MAX = 256
RESULTS_KEPT = 24  # make_chart 가 id 로 다시 그릴 수 있게 남기는 조회 결과 수
RATE_WAITS = (5.0, 15.0, 30.0, 60.0, None)  # 마지막 None: 더 기다리지 않고 실패

_sessions: dict[str, dict[str, Any]] = {}

NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?")
FREE_AFTER = re.compile(r"^\s*(년|세|살|개|가지|번|위|단계|월|일|분기|차|명당|배수|곳|시도|시군구)")


def _session(session_id: str | None) -> tuple[str, dict[str, Any]]:
    if session_id and session_id in _sessions:
        return session_id, _sessions[session_id]
    sid = session_id or f"I_{uuid4().hex[:12]}"
    if len(_sessions) >= SESSIONS_MAX:
        _sessions.pop(next(iter(_sessions)))
    _sessions[sid] = {
        "history": [],
        "next_id": 0,
        "regions": set(),
        "refs": {},
        "combine_seen": set(),
        "results": {},  # 조회 결과 id → {shown, label} (make_chart 용)
        "drawn": [],  # 이번 턴에 그린 차트
    }
    return sid, _sessions[sid]


def _history_text(state: dict[str, Any]) -> str:
    lines = []
    for turn in state["history"][-HISTORY_TURNS:]:
        lines.append(f"사용자: {turn['user']}")
        for ev in turn.get("evidence") or []:
            lines.append(
                f"  (조회 {ev['id']}: {ev['input']} → {ev.get('restated') or ev['status']})"
            )
            lines += _earlier_refs(state, ev["id"])
        lines.append(f"챗봇: {turn['answer'][:ANSWER_CHARS]}")
    return "\n".join(lines) or "(첫 질문)"


EARLIER_REFS = 24  # 앞 조회 결과마다 조회 담당에게 보여 줄 칸 수


def _earlier_refs(state: dict[str, Any], rid: str) -> list[str]:
    """12/09: 앞 턴 조회 결과의 칸 ref · 값 — 앞에서 보인 값끼리 비교 · 차이를 다시 조회하지 않고
    combine · make_chart 로 쓰게 (GCP '두 값을 비교해줘'가 새로 조회해 서울만 다른 표로 바뀐 일)"""
    refs = [(k, v) for k, v in (state.get("refs") or {}).items() if k.split("#")[0] == rid]
    if not refs:
        return []
    shown = [
        f"{k} {v.get('where', '')} = {v.get('text', '')}".strip() for k, v in refs[:EARLIER_REFS]
    ]
    more = f" 외 {len(refs) - EARLIER_REFS}칸" if len(refs) > EARLIER_REFS else ""
    chartable = rid in (state.get("results") or {})
    return [f"    값({'그래프 가능' if chartable else '그래프 불가'}): " + "; ".join(shown) + more]


# ── 도구 ──────────────────────────────────────────────────────────────


def _observe_lookup(rid: str, text: str, b: dict[str, Any], state: dict) -> dict[str, Any]:
    """B → LLM 에 보여 줄 관찰. 값마다 ref(S1#1)를 붙여 combine 이 쓸 수 있게."""
    obs = {"id": rid, "tool": "query_statistics", "input": text, **b}
    n = 0
    shown = []
    for r in b.get("results") or []:
        cells = []
        for c in r["cells"]:
            n += 1
            ref = f"{rid}#{n}"
            state["refs"][ref] = {**c, "unit": r.get("unit"), "where": f"{r['label']} {c['where']}"}
            cells.append({"ref": ref, "where": c["where"], "text": c["text"]})
        shown.append({**r, "cells": cells})
    if shown:
        obs["results"] = shown
    return obs


def _definitions(term: str) -> list[dict[str, Any]]:
    from app.core.stats_db import rows
    from app.services import indicators

    key = re.sub(r"\s+", "", term)

    def hit(name: str) -> bool:
        name = re.sub(r"\s+", "", name)
        return bool(key) and (key in name or name in key)

    found: dict[str, dict[str, Any]] = {}
    for name, spec in indicators.INDICATORS.items():
        if hit(name):
            found[name] = {
                "name": name,
                **{
                    k: spec[k]
                    for k in ("formula", "unit", "meaning")
                    if isinstance(spec.get(k), str)
                },
            }
    try:
        dict_rows = rows("select name, unit, method, aliases, note from mart.indicator_dict")
    except Exception:  # 사전을 못 읽어도 코드 정의로 답한다
        logger.exception("지표 사전 읽기 실패")
        dict_rows = []
    for row in dict_rows:
        names = [row["name"], *json.loads(row.get("aliases") or "[]")]
        if any(hit(n) for n in names):
            entry = found.setdefault(row["name"], {"name": row["name"]})
            entry.setdefault("unit", row.get("unit"))
            if row.get("note"):
                entry["note"] = row["note"]
    return list(found.values())[:4]


# 12/10: 사람 집단 낱말의 정해진 나이 (askflow/prompts/plan.md 기본 정의와 같게 — 세진 12/07 ·
# 12/10)
GROUP_AGES: dict[str, tuple[int, int | None]] = {
    "어린이": (0, 12), "아이": (0, 12), "아동": (0, 12),
    "영유아": (0, 5), "청소년": (9, 24), "청년": (19, 34),
    "노인": (65, None), "고령자": (65, None), "어르신": (65, None),
}  # fmt: skip
SAID_AGE = re.compile(r"\d+\s*(세|살|대)")
AGE_SPANS = (
    (re.compile(r"(\d+)\s*[~\-]\s*(\d+)\s*세"), lambda m: (int(m[1]), int(m[2]))),
    (re.compile(r"(\d+)\s*세\s*이상"), lambda m: (int(m[1]), None)),
    (re.compile(r"(\d+)\s*세\s*이하"), lambda m: (0, int(m[1]))),
    (re.compile(r"(\d+)\s*세\s*미만"), lambda m: (0, int(m[1]) - 1)),
)
SWAPPED_GROUPS = ("유소년", "생산연령")  # 사용자가 안 한 통계 용어로 바꿔 넣는 일이 있던 이름


def group_age_check(text: str, said: str) -> list[str]:
    """엔진에 넘기는 문장의 사람 집단 대조 (12/07 GCP: '아이 비율'을 조회 담당이 '유소년 인구,
    0~14세'로
    바꿔 넘김). 사용자가 나이를 말하지 않고 집단 낱말만 말했을 때, 문장의 나이가 정해진 정의와
    다르거나
    사용자가 안 한 집단 이름(유소년 등)을 붙였으면 이유를 돌려준다. 고치기는 조회 담당이 한다"""
    if not said or SAID_AGE.search(said):
        return []
    groups = [g for g in GROUP_AGES if g in said]
    if not groups:
        return []
    allowed = {GROUP_AGES[g] for g in groups}
    spans = [(m[0], conv(m)) for pat, conv in AGE_SPANS for m in pat.finditer(text)]
    problems = [
        f"'{raw}'는 사용자가 말하지 않은 나이 — '{'·'.join(groups)}'는 사용자 말 그대로 넣는다"
        " (원칙 4: 나이 정의는 엔진이 정한다)"
        for raw, span in spans
        if span not in allowed
    ]
    problems += [
        f"'{w}'는 사용자가 하지 않은 말 — '{'·'.join(groups)}'를"
        " 다른 집단으로 바꾸지 않는다 (원칙 4)"
        for w in SWAPPED_GROUPS
        if w in text and w not in said
    ]
    return problems


async def _run_tool(
    call: dict[str, Any], rid: str, state: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """도구 하나. (LLM 에 보여 줄 관찰, 엔진 상태 또는 None)"""
    tool, text = call.get("tool"), (call.get("input") or "").strip()
    try:
        if tool == "make_chart":
            drawn, got = chart_tool.make_chart(call, state["results"])
            if drawn:
                state["drawn"][:] = drawn
            return {"id": rid, "tool": tool, "sources": call.get("sources"), **got}, None
        if tool == "combine":
            out, problem = combine_tool.run(call, state["refs"], state["combine_seen"])
            if out is None:
                return {
                    "id": rid,
                    "tool": tool,
                    "inputs": call.get("inputs"),
                    "error": problem,
                }, None
            state["refs"][rid] = {**out, "where": call.get("label") or "", "text": out["text"]}
            return {
                "id": rid,
                "tool": tool,
                "label": call.get("label"),
                "op": call.get("op"),
                "ref": rid,
                "text": out["text"],
                "how": out["how"],
                # 엮은 조회 결과 — 앞 턴 결과를 다시 쓰면 그 값 · 출처를 답에 넣는다 (_reused)
                "inputs": call.get("inputs"),
                **({"warning": out["warning"]} if out.get("warning") else {}),
            }, None
        if not text:
            return {"id": rid, "tool": tool, "error": "input 이 비었습니다"}, None
        if tool == "resolve_region":
            got = await asyncio.to_thread(regions.resolve, text)
            state["regions"] |= regions.official_names(got)
            return {"id": rid, "tool": tool, **got}, None
        if tool == "query_statistics":
            problems = await asyncio.to_thread(regions.region_check, text, state["regions"])
            if problems:
                return {
                    "id": rid,
                    "tool": tool,
                    "input": text,
                    "error": "지역 대조",
                    "problems": problems,
                }, None
            if problems := group_age_check(text, state.get("said") or ""):
                return {
                    "id": rid,
                    "tool": tool,
                    "input": text,
                    "error": "사람 집단 대조",
                    "problems": problems,
                }, None
            st = await engine.lookup(text, state.get("context"))
            obs = _observe_lookup(rid, text, engine.result(st), state)
            shown = (st.get("facts") or {}).get("shown") or []
            if shown:
                kept = state["results"]
                kept[rid] = {
                    "shown": shown,
                    "label": obs.get("restated") or text,
                    # 계산 없이 표에서 꺼낸 값 이름 (그래프는 계산한 결과부터 그린다)
                    "raw": list(((st.get("facts") or {}).get("values") or {}).keys()),
                    # 순위 결과 → 그 입력 (그래프는 순위 숫자 대신 입력 값을 순위 순서로 그린다)
                    "ranks": chart_tool.rank_inputs((st.get("plan") or {}).get("steps")),
                    # 다음 턴에 차트 · 계산으로 다시 쓸 때 답 쓰기 · 출처에 넣을 것 (_reused)
                    "obs": {
                        k: obs[k]
                        for k in ("id", "tool", "input", "restated", "status", "results", "sources")
                        if k in obs
                    },
                    "table_sources": respond._sources(st),  # noqa: SLF001
                    # '이렇게 구했어요' 기록 — 다음 턴에 이 결과를 다시 쓰면 그 턴에도 보인다
                    "provenance": provenance.build(st),
                }
                while len(kept) > RESULTS_KEPT:
                    kept.pop(next(iter(kept)))
                obs["chartable"] = chart_tool._engine_chart(kept[rid]) is not None  # noqa: SLF001
            return obs, st
        if tool == "find_tables":
            st = await engine.find_tables(text)
            listed = await engine.table_list(st)
            return {
                "id": rid,
                "tool": tool,
                "input": text,
                "tables": await asyncio.to_thread(_with_years, listed),
            }, st
        if tool == "lookup_definition":
            defs = await asyncio.to_thread(_definitions, text)
            return {"id": rid, "tool": tool, "input": text, "found": defs}, None
    except Exception as e:  # 한 도구가 실패해도 나머지로 답한다
        logger.exception("도구 실패: %s", tool)
        return {"id": rid, "tool": tool, "input": text, "error": type(e).__name__}, None
    return {"id": rid, "tool": tool, "error": "모르는 도구"}, None


def _with_years(listed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """표 안내에 수록 기간 · 장래추계 표인지를 붙인다 — 미래 값 볼 방법을 물을 때
    '[표]로 [끝]년까지 볼 수 있다'를 쓰게 (원칙 8, 12/07 세진). 기간 · 추계 여부는 DB 에서 코드가"""
    out = []
    for t in listed:
        span = askflow_plan._span(t["tbl_id"])  # noqa: SLF001
        out.append(
            {
                **t,
                "years": f"{span[0]}~{span[1]}년" if span else None,
                "projection": askflow_plan.is_projection_table(t["tbl_id"]),
            }
        )
    return out


# ── LLM ───────────────────────────────────────────────────────────────


async def _agent_step(messages: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
    """조회 담당(Qwen) 한 걸음. Qwen 이 안 되면 HCX 로 넘기고 그렇다고 기록한다."""
    schema = prompt.AGENT_SCHEMA
    try:
        text, model = await llm._call_primary(messages, schema, "low", MAX_TOKENS)  # noqa: SLF001
        return llm_json.loads(text)[0], model
    except (httpx.TransportError, httpx.HTTPStatusError, llm.LLMTruncated) as e:
        logger.warning("조회 담당 Qwen 실패 → HCX: %s", e)
    from app.services.hcx_client import HcxError

    for wait in RATE_WAITS:  # HCX 요청 한도(429): 기다렸다가 다시
        try:
            text = await llm._call_hcx(messages, schema, MAX_TOKENS)  # noqa: SLF001
            return llm_json.loads(text)[0], f"{llm.HCX_MODEL} (Qwen 실패)"
        except HcxError as e:
            if ("429" not in str(e) and "Too many" not in str(e)) or wait is None:
                raise
            await asyncio.sleep(wait)
    return None, ""


async def _write(user: str, qwen_first: bool = False, system: str | None = None) -> tuple[str, str]:
    """답 쓰기(Sonnet). Sonnet 이 안 되면 Qwen 으로 쓰고 모델 이름에 남긴다.
    qwen_first: 잡담은 Qwen 이 먼저 쓰고, Qwen 이 안 되면 Sonnet (12/08 세진)"""
    if qwen_first:
        try:
            res = await llm.chat_json(
                prompt.writer_system(), user, prompt.WRITER_SCHEMA, max_tokens=WRITER_TOKENS
            )
            if answer := str(res.data.get("answer") or ""):
                return answer, f"{res.model} (잡담)"
        except Exception as e:  # noqa: BLE001 — Qwen 못 씀 → Sonnet
            logger.warning("잡담 Qwen 실패 → Sonnet: %s", e)
    if llm._claude_ready():  # noqa: SLF001
        try:
            text = await llm._call_claude(  # noqa: SLF001
                system or prompt.writer_system(), user, prompt.WRITER_SCHEMA, "low", WRITER_TOKENS
            )
            return str(llm.parse_json(text).get("answer") or ""), WRITER_MODEL
        except Exception as e:  # noqa: BLE001 — 연결 · 거절 · JSON 아님 모두 Qwen 으로
            logger.warning("답 쓰기 Sonnet 실패 → Qwen: %s", e)
    res = await llm.chat_json(
        system or prompt.writer_system(), user, prompt.WRITER_SCHEMA, max_tokens=WRITER_TOKENS
    )
    return str(res.data.get("answer") or ""), f"{res.model} (Sonnet 못 씀)"


def _numbers_in(text: str) -> set[str]:
    return {m.group().replace(",", "") for m in NUMBER.finditer(text or "")}


def unsupported_numbers(answer: str, allowed_text: str) -> list[str]:
    """답에 있는데 근거(도구 결과 · 앞 대화 · 질문)에 없는 숫자. 연도 · 나이 · 개수는 뺀다."""
    allowed = _numbers_in(allowed_text)
    bad = []
    for m in NUMBER.finditer(answer or ""):
        raw = m.group().replace(",", "")
        if raw in allowed or FREE_AFTER.match(answer[m.end() :]):
            continue
        if raw.isdigit() and int(raw) < 10:
            continue
        if "." in raw and raw.rstrip("0").rstrip(".") in allowed:
            continue
        bad.append(m.group())
    return bad


# ── 앞 대화 정보 · 표 안내 ─────────────────────────────────────────────

PREV_TABLES = 3


def _context(state: dict[str, Any], relation: str) -> dict[str, Any] | None:
    """이어 묻기 · 되묻기 답 턴: 앞 턴 조회가 쓴 표 · 계획 조건을 엔진에 참고로 넘긴다
    (askflow 에서 고친 구조 C · 조건 기억을 통합 경로에도, 12/06). 새 질문이면 넘기지 않는다."""
    if relation not in ("followup", "clarify_reply"):
        return None
    for turn in reversed(state["history"]):
        done = [ev for ev in turn.get("evidence") or [] if ev.get("status") == "answered"]
        if not done:
            continue
        tables: list[dict[str, Any]] = []
        for ev in done:
            for t in ev.get("tables") or []:
                if t not in [x["tbl_id"] for x in tables]:
                    tables.append({"tbl_id": t, "asked": ev.get("input")})
        conds = [
            {"asked": ev.get("input"), **ev["conditions"]} for ev in done if ev.get("conditions")
        ]
        ctx = {}
        if tables:
            ctx["prev_tables"] = tables[:PREV_TABLES]
        if conds:
            ctx["prev_conditions"] = conds[:2]
        return ctx or None
    return None


async def _table_query(question: str, route: router.Route, state: dict[str, Any]) -> str:
    """표 안내 갈래의 검색 문장. 이어 묻기 · 되묻기 답이면 앞 대화로 혼자 읽히는 문장을 LLM 이 쓴다
    (12/07: '아니야 표 있어 찾아봐'를 그대로 검색해 반려동물 대신 인구 · 가구 표를 안내함).
    새 질문이거나 다시 쓰기에 실패하면 사용자 말 그대로"""
    if route.relation == "new" or not state["history"]:
        return question
    try:
        res = await llm.chat_json(
            prompt.TABLE_QUERY,
            router.state_text(state["history"], question),
            prompt.TABLE_QUERY_SCHEMA,
            max_tokens=300,
        )
    except Exception as e:  # noqa: BLE001 — 다시 쓰기는 보조: 실패하면 사용자 말 그대로
        logger.warning("표 안내 검색 문장 다시 쓰기 실패: %s", e)
        return question
    return str(res.data.get("query") or "").strip() or question


async def _tables_for(engine_states: dict[str, Any]) -> list[dict[str, Any]]:
    """표 안내는 항상 (세진 12/05): 이번 턴 조회들이 고른 표 + 다음 후보, 겹치지 않게 최대 6개"""
    out: list[dict[str, Any]] = []
    for st in engine_states.values():
        for t in await engine.table_list(st):
            if t.get("tbl_id") and t["tbl_id"] not in [x["tbl_id"] for x in out]:
                out.append(t)
    return out[:6]


# ── 한 턴 ─────────────────────────────────────────────────────────────

ROUTE_KO = {
    "chat": "인사 · 잡담",
    "refuse": "거절 (범위 밖 · 원인 · 전망)",
    "tables": "표 안내",
    "concept": "개념 · 정의",
    "numeric": "통계 수치",
}
RELATION_KO = {"new": "새 질문", "followup": "이어 묻기", "clarify_reply": "되물은 것에 대한 답"}


async def _lookup(
    question: str,
    rel: str,
    state: dict[str, Any],
    hint: str | None = None,
    fixed: str | None = None,
) -> tuple[dict[str, Any] | None, list[dict], dict[str, Any], list[dict]]:
    """수치 갈래: 조회 담당(Qwen)이 지역 확인 · 질문 정리 · 엔진 호출. 답은 쓰지 않는다.
    hint: 자기 점검(integrated_reflect)이 다시 돌릴 때 붙이는 앞 시도의 문제 · 고칠 방향

    fixed: 용어 고르기(basis)가 정한 기준 — 조회 담당이 바꾸지 않게 함께 넘긴다.
    → (끝낸 결정 {action: done|ask, ask, options}, 관찰, 엔진 상태, 걸음 기록)
    """
    messages = [
        {"role": "system", "content": prompt.agent_system()},
        {
            "role": "user",
            "content": f"## 오늘\n{date.today():%Y-%m-%d}\n\n## 앞 대화\n{_history_text(state)}\n\n"
            f"## 갈래\n{RELATION_KO.get(rel, rel)}\n\n"
            + (f"{fixed}\n\n" if fixed else "")
            + f"## 지금 사용자 말\n{question}"
            + (f"\n\n{hint}" if hint else ""),
        },
    ]
    observations: list[dict[str, Any]] = []
    engine_states: dict[str, Any] = {}
    steps: list[dict[str, Any]] = []
    # 12/10: 사람 집단 대조용 — 이 대화에서 사용자가 한 말 (앞 턴 '우리 동네 아이 비율' + 지금
    # '강원도')
    state["said"] = " ".join([*(t.get("user") or "" for t in state["history"]), question])
    gate = asyncio.Semaphore(TOOL_CONCURRENCY)
    used = 0

    async def limited(call: dict[str, Any], rid: str):
        async with gate:
            return await _run_tool(call, rid, state)

    for step in range(MAX_STEPS + 1):
        if step == MAX_STEPS:
            messages.append({"role": "user", "content": prompt.AGENT_LAST})
        decision, model = await _agent_step(messages)
        if decision is None:
            steps.append({"step": step, "error": "JSON 아님"})
            return None, observations, engine_states, steps
        steps.append(
            {"step": step, "model": model}
            | {k: decision.get(k) for k in ("thought", "action", "calls", "ask")}
        )
        messages.append({"role": "assistant", "content": json.dumps(decision, ensure_ascii=False)})
        if decision.get("action") != "call":
            return decision, observations, engine_states, steps
        batch = [c for c in decision.get("calls") or [] if isinstance(c, dict)][: MAX_CALLS - used]
        if not batch or step == MAX_STEPS:
            messages.append({"role": "user", "content": prompt.AGENT_LAST})
            continue
        used += len(batch)
        # combine 은 같은 묶음의 조회가 끝난 뒤 (방금 받은 ref 를 쓸 수 있게)
        later = ("combine", "make_chart")
        first = [c for c in batch if c.get("tool") not in later]
        after = [c for c in batch if c.get("tool") in later]
        ids = {}
        for c in first + after:
            state["next_id"] += 1
            prefix = {"combine": "C", "resolve_region": "R", "make_chart": "G"}.get(
                c.get("tool"), "S"
            )
            ids[id(c)] = f"{prefix}{state['next_id']}"
        outs = await asyncio.gather(*(limited(c, ids[id(c)]) for c in first))
        outs += [await _run_tool(c, ids[id(c)], state) for c in after]
        batch_obs = []
        for c, (obs, st) in zip(first + after, outs, strict=True):
            batch_obs.append(obs)
            if st is not None:
                engine_states[ids[id(c)]] = st
        observations += batch_obs
        messages.append(
            {
                "role": "user",
                "content": "## 도구 결과\n"
                + json.dumps(batch_obs, ensure_ascii=False, default=str),
            }
        )
    return None, observations, engine_states, steps


def _writer_input(
    question: str, route: router.Route, state: dict[str, Any], evidence: dict[str, Any]
) -> str:
    parts = [
        f"## 오늘\n{date.today():%Y-%m-%d}",
        f"## 앞 대화\n{_history_text(state)}",
        f"## 사용자 말\n{question}",
        f"## 갈래\n{ROUTE_KO.get(route.route, route.route)}"
        + (f" · {RELATION_KO.get(route.relation, route.relation)}" if state["history"] else ""),
    ]
    for title, key in (
        (
            "정한 기준 (이 기준으로 바로 답할 것 — 기준을 되묻지 말 것. 다른 기준은 답 끝에 코드가 "
            "주석으로 붙이므로 답에서 길게 되풀이하지 말 것)",
            "basis",
        ),
        ("답할 수 없는 부분이 섞임", "declined"),
        ("엔진에 넘긴 질문 (조회 담당이 정리한 것)", "asked"),
        ("근거: 지역 확인 · 엔진 결과 · combine 결과", "observations"),
        (
            "근거: 앞 턴 조회 결과 (이번 턴에 차트 · 계산으로 다시 씀 — 표로 보여 줄 수 있음)",
            "earlier",
        ),
        ("지표 정의", "definitions"),
        ("찾은 표", "tables"),
        ("되물을 것", "ask"),
    ):
        if evidence.get(key):
            parts.append(
                f"## {title}\n" + json.dumps(evidence[key], ensure_ascii=False, default=str)
            )
    return "\n\n".join(parts)


async def handle(
    session_id: str | None, question: str, user_id: int | None = None, screen: bool = False
) -> dict[str, Any]:
    """screen: 화면(/ask)용. 출처를 답 글에 붙이지 않고(화면이 출처 목록으로 그림)
    엔진 상태(engine_states)를 함께 돌려준다 — integrated_screen 이 표 카드 · 조건 칩을 만든다"""
    start = time.perf_counter()
    sid, state = _session(session_id)
    progress.now("질문 이해")
    # 장난 질문 (EASTER_EGG=1 일 때만): 정규식에 걸리면 Jev 가 판단, 아니면 아래 흐름 그대로
    hit, egg = await easter.asks_prettiest(question)
    if hit:
        out, turn = easter.reply(sid, question, egg, start, screen)
        state["history"].append(turn)
        return out
    # 갈래 고르기와 용어 고르기(기준 묶음)는 서로 기다리지 않고 동시에 (둘 다 Jev)
    route, pick = await asyncio.gather(
        router.choose(question, state["history"]),
        basis.choose(router.state_text(state["history"], question)),
    )
    route = _picked_option(route, question, state["history"])
    state["context"] = _context(state, route.relation)
    if pick.clarify:
        # 기준을 정하지 못했어도(unclear · 확신 낮음) 엔진보다 먼저 되묻지 않는다
        # (세진 12/07: 자료가 있는지 · 무엇으로 셀지는 표를 찾아보고 정한다).
        # 기준은 정하지 않고 엔진으로 — 이어 묻기면 표 고르기가 앞 턴 표를 먼저 보고,
        # 엔진이 부족하다고(needs) 하면 그때 되묻는다. 값이 나온 조사의 셈 기준은
        # 답 끝 안내(basis.note)가 밝힌다. '원주는?'(0.44) · '개만 기르는 가구'(0.34)가
        # 표를 찾아보지도 않고 되묻던 것
        pick = basis.Pick(
            group=pick.group,
            trace=pick.trace
            | {"deferred_clarify": True, "kept_prev_table": bool(state["context"])},
        )
    out, turn = await _answer(sid, question, route, pick, state, screen, start)
    state["history"].append(turn)
    return out


def _picked_option(
    route: router.Route, question: str, history: list[dict[str, Any]]
) -> router.Route:
    """앞 턴이 되물었고 지금 말이 그 보기 글과 같으면(버튼을 누름) 되묻기 답이다 (12/07 세진).
    버튼은 정의상 앞 질문의 답이라 Jev 에 맡기지 않는다 — '공식 추계 보기 — [표]'를 새 질문으로
    보고 서울 · 2030년을 빼고 조회한 일 (8003). 되묻기는 수치 갈래에서만 하므로 갈래도 수치"""
    if not history or not history[-1].get("asked"):
        return route
    if question.strip() not in {o.strip() for o in history[-1].get("options") or []}:
        return route
    trace = {k: v for k, v in route.trace.items() if k != "declined"}
    return router.Route(
        "numeric",
        "clarify_reply",
        route.by,
        trace | {"picked_option": True, "jev": [route.route, route.relation]},
    )


async def _answer(
    sid: str,
    question: str,
    route: router.Route,
    pick: Any,
    state: dict[str, Any],
    screen: bool,
    start: float,
    hint: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """갈래 · 기준을 고른 뒤 한 턴: 근거 모으기 → 답 쓰기 → 숫자 대조 → (응답, 세션 기록에 넣을 턴).
    자기 점검이 다시 돌 때(hint)도 이것을 세션 사본으로 부른다 (integrated_reflect)"""
    state["drawn"] = []
    evidence: dict[str, Any] = {}
    observations: list[dict[str, Any]] = []
    engine_states: dict[str, Any] = {}
    steps: list[dict[str, Any]] = []
    asked = False
    done: dict[str, Any] | None = None
    reused: list[dict[str, Any]] = []
    tables_seen: list[dict[str, Any]] = []
    basis_record: dict[str, Any] = {}
    answered = False
    if route.route == "numeric":
        progress.now("통계 조회·계산")
        if pick.option:
            evidence["basis"] = {
                "묶음": pick.group["name"],
                "기준": pick.option["label"],
                "셈": pick.option["how"],
            }
        fixed = pick.fixed_text()
        if route.trace.get("declined"):  # 섞인 질문 (결정 A): 답할 수 있는 물음만 조회
            evidence["declined"] = prompt.DECLINED_WRITER
            fixed = "\n\n".join(x for x in (fixed, prompt.DECLINED_LOOKUP) if x)
        done, observations, engine_states, steps = await _lookup(
            question, route.relation, state, hint=hint, fixed=fixed
        )
        evidence["asked"] = [
            {"id": o["id"], "input": o.get("input"), "restated": o.get("restated")}
            for o in observations
            if o.get("tool") == "query_statistics"
        ]
        evidence["observations"] = observations
        reused = _reused(observations, state)
        if reused:
            evidence["earlier"] = [r["obs"] for r in reused]
        if done and done.get("action") == "ask":
            asked = True
            evidence["ask"] = {"ask": done.get("ask"), "options": done.get("options") or []}
        tables_seen = await _tables_for(engine_states)
        answered = any(
            o.get("status") == "answered"
            for o in observations
            if o.get("tool") == "query_statistics"
        )
        if tables_seen and not answered and not asked:  # 못 냈으면 볼 수 있는 표를 안내
            evidence["tables"] = tables_seen
    elif route.route == "concept":
        evidence["definitions"] = await asyncio.to_thread(_definitions, question) or [
            "(이 서비스의 지표 사전에서 찾지 못함)"
        ]
    elif route.route == "tables":
        progress.now("통계표 찾기")
        st = await engine.find_tables(await _table_query(question, route, state))
        engine_states["T"] = st
        evidence["tables"] = await engine.table_list(st) or ["(맞는 표를 찾지 못함)"]

    card = None
    if route.route == "numeric" and not asked and answered:
        # 셈 기준 안내 (코드, 답 끝 주석) — 값을 낸 답에만. 못 낸 답 · 되물은 답에는 붙이지 않는다: 값이 나온 조사의 셈 기준 + 고른 묶음의 다른 기준 — 설명만
        card, basis_record = await basis.note(pick, engine_states)
        if basis_record.get("mismatch") and evidence.get("basis"):
            evidence["basis"]["주의"] = (
                f"값이 나온 표는 정한 기준과 다른 조사({', '.join(basis_record['surveys'])})입니다. "
                "값을 정한 기준 이름으로 부르지 말고, 값이 나온 조사 이름대로 쓸 것"
            )

    progress.now("답변 정리")
    user = _writer_input(question, route, state, evidence)
    chosen = done.get("reuse_sources") if done and done.get("action") == "done" else None
    keep = chosen if isinstance(chosen, list) else None
    # 자리 표시로 숫자 쓰기 (12/10 세진: 개발셋 100문항 비교 뒤 기본으로). 0 이면 지금처럼 숫자를 직접
    # 쓰고
    # 대조만,
    # both 는 실험실 비교 (두 방식으로 쓰고 LAB_DUMP_DIR 에 기록, 화면에는 지금 방식)
    mode = os.environ.get("ASKFLOW_WRITE_SLOTS", "1")
    slots_ok = route.route == "numeric" and any(o.get("results") for o in observations)
    if mode == "1" and slots_ok:
        answer, writer_model, checks, _ = await _write_slots(
            user, user, observations, state["refs"], keep
        )
    elif mode == "both" and slots_ok:

        async def timed(coro):
            t0 = time.perf_counter()
            got = await coro
            return got, round(time.perf_counter() - t0, 1)

        (old, t_old), (new, t_new) = await asyncio.gather(
            timed(_write_checked(user, user, observations, keep=keep)),
            timed(_write_slots(user, user, observations, state["refs"], keep)),
        )
        answer, writer_model, checks = old
        _lab_compare(
            question,
            {"answer": old[0], "checks": old[2], "sec": t_old},
            {"answer": new[0], "checks": new[2], "sec": t_new, **new[3]},
        )
    else:
        answer, writer_model, checks = await _write_checked(
            user,
            user,
            observations,
            qwen_first=route.route == "chat",
            keep=keep,
        )

    if card:
        answer = answer.rstrip() + "\n\n" + card

    sources = list(
        dict.fromkeys(
            s
            for o in [*observations, *(r["obs"] for r in reused)]
            if o.get("tool", "query_statistics") == "query_statistics"
            for s in o.get("sources") or []
        )
    )
    answer = with_sources(answer, sources, asked, screen)
    lookups = [o for o in observations if o.get("tool") == "query_statistics"]
    turn = {
        "user": question,
        "answer": answer,
        "asked": asked,
        # 되물은 보기 — 다음 턴에 사용자가 그 보기를 골랐는지 코드가 본다 (_picked_option)
        "options": [str(o) for o in (evidence.get("ask") or {}).get("options") or []]
        if asked
        else [],
        "evidence": [
            {
                "id": o["id"],
                "input": o.get("input"),
                "status": o.get("status"),
                "restated": o.get("restated"),
                # 다음 이어 묻기 턴에 엔진으로 넘길 표 · 계획 조건 (_context)
                "tables": [t]
                if (t := ((engine_states.get(o["id"]) or {}).get("pick") or {}).get("tbl_id"))
                else [],
                "conditions": follow._conditions(engine_states.get(o["id"])),  # noqa: SLF001
                # 갈래 고르기가 다음 턴에 읽을 '보여 준 값' (router.state_text)
                "values": [
                    f"{c['where']} {c['text']}"
                    for r in (o.get("results") or [])[:2]
                    for c in (r.get("cells") or [])[:3]
                ],
            }
            for o in lookups
        ],
    }
    out = {
        "session_id": sid,
        "question": question,
        "route": route.route,
        "relation": route.relation,
        "status": "clarify"
        if asked
        else "chart"
        if state["drawn"] and not lookups
        else _status(
            route.route, lookups, observations, _from_history(route, done, checks, answer)
        ),
        "answer": answer,
        "full_answer": True,
        "sources": [{"name": s} for s in sources],
        # 화면 출처 · 표 카드에 더할 앞 턴 표 (이번 턴 엔진 상태에는 없음)
        "reused_sources": [s for r in reused for s in r.get("table_sources") or []],
        "tables": tables_seen if route.route == "numeric" else evidence.get("tables"),
        "chart": state["drawn"][0] if state["drawn"] else None,
        "charts": state["drawn"] if len(state["drawn"]) > 1 else None,
        "trace": {
            "route": {"route": route.route, "relation": route.relation, "by": route.by}
            | route.trace,
            "basis": pick.trace | basis_record,
            "agent": steps,
            "agent_tools": observations,
            "writer": {"model": writer_model, "checks": checks},
            "engine_calls": len(engine_states),
            "engine_trace": {
                k: [
                    {kk: vv for kk, vv in t.items() if kk in ("node", "model", "errors", "missing")}
                    for t in (st.get("trace") or [])
                ]
                for k, st in engine_states.items()
            },
            "agent_ms": round((time.perf_counter() - start) * 1000),
        },
    }
    if screen:
        out["engine_states"] = engine_states
        out["ask"] = evidence.get("ask")
        out["lookups"] = _full_lookups([*observations, *(r["obs"] for r in reused)], state)
        out["provenance"] = _mark_used(
            _provenance(observations, engine_states, reused, state["refs"]), observations, answer
        )
    # 자기 점검(integrated_reflect)이 읽는 재료 — 화면 모양(to_screen)은 쓰지 않는다
    out["_reflect"] = {
        "route": route,
        "pick": pick,
        "writer_input": user,
        "engine_states": engine_states,
        "done": {"action": "ask", **evidence["ask"]} if asked else None,
        "sources": sources,
        "asked": asked,
        "screen": screen,
    }
    return out, turn


async def _write_checked(
    user: str,
    allowed: str,
    observations: list[dict[str, Any]],
    qwen_first: bool = False,
    keep: list[str] | None = None,
) -> tuple[str, str, list[dict[str, Any]]]:
    """답 쓰기 + 숫자 대조 → (답, 쓴 모델, 검사 기록).
    allowed: 답에 나와도 되는 숫자가 든 글 (답 쓰기 입력 — 점검이 붙인 문제 글은 빼고)
    keep: 조회 담당이 끝낼 때 고른 근거 id (reuse_sources). 정형 문장은 그것만 나열한다"""
    answer, writer_model = await _write(user, qwen_first)
    bad = unsupported_numbers(answer, allowed)
    checks: list[dict[str, Any]] = []
    if bad:  # 숫자 대조: 이유를 붙여 한 번만 다시, 그래도면 엔진 결과로 만든 정형 문장
        checks.append({"unsupported_numbers": bad})
        answer2, writer_model = await _write(
            user + prompt.NUMBER_FIX.format(answer=answer, numbers=", ".join(bad))
        )
        bad = unsupported_numbers(answer2, allowed)
        if bad and os.environ.get("ASKFLOW_SHOW_DRAFT", "1") != "0":
            # 시험 기간(세진 12/05): 정형 문장 대신 LLM 답을 보여 주고 걸린 이유를 주의로 밝힌다
            checks.append({"unsupported_numbers": bad, "draft": True})
            answer2 = (
                answer2.rstrip() + f"\n\n※ 답 검사(시험 표시): 근거에 없는 숫자 {', '.join(bad)}"
            )
        elif bad:
            checks.append({"unsupported_numbers": bad, "fallback": True})
            answer2 = _fallback(observations, keep)
        answer = answer2
    return answer, writer_model, checks


# 자리 표시 (12/10 세진 실험): [S2#3] · [C4] · [S2#3:만] — 코드가 근거 값으로 채운다
SLOT = re.compile(r"\[((?:S|C)\d+(?:#\d+)?)(?::(만|억))?\]")
SLOT_SCALE = {"만": 1e4, "억": 1e8}


def _scaled(value: float, scale: str, unit: str) -> str:
    x = value / SLOT_SCALE[scale]
    s = f"{x:,.0f}" if abs(x) >= 100 else f"{x:,.1f}".rstrip("0").rstrip(".")
    return f"{s}{scale}" + (f" {unit}" if unit else "")


def fill_slots(answer: str, refs: dict[str, dict[str, Any]]) -> tuple[str, list[str]]:
    """자리 표시를 근거 값으로 → (채운 답, 근거에 없는 ref). 값 글(text)을 그대로 쓰고, :만 · :억은
    값을
    어림"""
    unknown: list[str] = []

    def put(m: re.Match) -> str:
        ref, scale = m[1], m[2]
        r = refs.get(ref)
        if not r:
            unknown.append(ref)
            return m[0]
        v = r.get("value")
        if scale and isinstance(v, (int, float)):
            return _scaled(float(v), scale, str(r.get("unit") or ""))
        return str(r.get("text") or v)

    return SLOT.sub(put, answer or ""), unknown


async def _write_slots(
    user: str,
    allowed: str,
    observations: list[dict[str, Any]],
    refs: dict[str, dict[str, Any]],
    keep: list[str] | None = None,
) -> tuple[str, str, list[dict[str, Any]], dict[str, Any]]:
    """자리 표시로 답 쓰기 → (채운 답, 쓴 모델, 검사 기록, 자리 정보). 값은 코드가 채우고, 자리 밖에
    쓴
    숫자 · 근거에 없는 ref 만 검사한다. 걸리면 이유를 붙여 한 번 다시, 그래도면 지금과 같은 처리"""
    system = prompt.writer_system_slots()
    raw, model = await _write(user, system=system)
    checks: list[dict[str, Any]] = []

    def problems(text: str) -> tuple[list[str], list[str], str]:
        filled, unknown = fill_slots(text, refs)
        bad = unsupported_numbers(SLOT.sub("", text), allowed)
        return bad, unknown, filled

    bad, unknown, filled = problems(raw)
    first = {"raw": raw, "slots": len(SLOT.findall(raw)), "bad": bad, "unknown": unknown}
    if bad or unknown:
        checks.append({"unsupported_numbers": bad, "unknown_refs": unknown})
        why = []
        if bad:
            why.append(f"자리 밖에 숫자를 직접 씀(근거에 없음): {', '.join(bad)}")
        if unknown:
            why.append(f"근거에 없는 ref: {', '.join(unknown)}")
        raw, model = await _write(
            user + prompt.SLOT_FIX.format(answer=raw, problems="\n".join(why)), system=system
        )
        bad, unknown, filled = problems(raw)
        if (bad or unknown) and os.environ.get("ASKFLOW_SHOW_DRAFT", "1") != "0":
            checks.append({"unsupported_numbers": bad, "unknown_refs": unknown, "draft": True})
            filled = (
                filled.rstrip()
                + f"\n\n※ 답 검사(시험 표시): 근거에 없는 숫자 · ref {', '.join(bad + unknown)}"
            )
        elif bad or unknown:
            checks.append({"unsupported_numbers": bad, "unknown_refs": unknown, "fallback": True})
            filled = _fallback(observations, keep)
    info = {"first": first, "final_raw": raw, "slots": len(SLOT.findall(raw))}
    return filled, model, checks, info


def _lab_compare(question: str, old: dict[str, Any], new: dict[str, Any]) -> None:
    """비교 모드(both) 전용 (12/10): 같은 근거로 쓴 지금 방식 · 자리 방식 답을
    LAB_DUMP_DIR/writer_compare.jsonl
    에"""
    folder = os.environ.get("LAB_DUMP_DIR")
    if not folder:
        return
    try:
        with open(os.path.join(folder, "writer_compare.jsonl"), "a", encoding="utf-8") as f:
            f.write(
                json.dumps({"question": question, "old": old, "slot": new}, ensure_ascii=False)
                + "\n"
            )
    except OSError:
        logger.exception("비교 기록 실패")


def with_sources(answer: str, sources: list[str], asked: bool, screen: bool) -> str:
    """화면이 아니면(시험 · 평가) 출처를 답 글 끝에 붙인다. 화면은 출처 목록으로 그림"""
    if sources and not asked and not screen:
        return answer.rstrip() + "\n\n" + "\n".join(f"출처: {s}" for s in sources)
    return answer


def _full_lookups(observations: list[dict[str, Any]], state: dict[str, Any]) -> list[dict]:
    """보고서에 담을 조회 결과: 칸마다 값 · 지역 · 시점 · 항목까지

    LLM 에 보여 준 칸은 ref · 글만이라, 값은 state["refs"] 에 남긴 칸에서 채운다.
    """
    out = []
    for o in observations:
        if o.get("tool") != "query_statistics" or not o.get("results"):
            continue
        results = []
        for r in o["results"]:
            cells = []
            for c in r.get("cells") or []:
                full = state["refs"].get(c.get("ref")) or {}
                cells.append(
                    {
                        "ref": c.get("ref"),
                        "where": c.get("where"),
                        "text": c.get("text"),
                        **{k: full.get(k) for k in ("value", "period", "region", "label")},
                    }
                )
            # method: 검정 · 예측 결과 표시 — 보고서 인사이트가 관측값으로 쓰지 않게 (12/07)
            keep = ("label", "unit", "more", "method")
            results.append({k: r[k] for k in keep if k in r} | {"cells": cells})
        out.append(
            {
                "id": o["id"],
                "input": o.get("input"),
                "restated": o.get("restated"),
                "results": results,
                "sources": o.get("sources") or [],
            }
        )
    return out


def _provenance(
    observations: list[dict[str, Any]],
    engine_states: dict[str, Any],
    reused: list[dict[str, Any]],
    refs: dict[str, Any],
) -> list[dict[str, Any]]:
    """'이렇게 구했어요' 칸 (12/07 세진): 조회마다 엔진이 필요하다고 본 값 · 고른 표와 칸 · 연산,
    대화 계층의 계산(combine), 이번 턴에 다시 쓴 앞 턴 결과. 모두 코드가 남긴 기록 그대로"""
    out = []
    for o in observations:
        if o.get("error"):
            continue
        if o.get("tool") == "query_statistics" and (st := engine_states.get(o["id"])):
            if got := provenance.build(st):
                out.append({"id": o["id"], "kind": "lookup", **got})
        elif o.get("tool") == "combine" and o.get("text"):
            # 입력은 결과 이름(LLM) 없이 칸의 지역 · 시점 · 값으로 (refs 는 엔진이 낸 칸)
            out.append(
                {
                    "id": o["id"],
                    "kind": "combine",
                    "op_ko": combine_tool.OPS.get(o.get("op"), o.get("op")),
                    "inputs": [_ref_line(r, refs.get(r)) for r in o.get("inputs") or []],
                    "text": o["text"],
                }
            )
    for r in reused:
        if r.get("provenance"):
            out.append({"id": r["obs"]["id"], "kind": "earlier", **r["provenance"]})
    return out


def _mark_used(
    items: list[dict[str, Any]], observations: list[dict[str, Any]], answer: str
) -> list[dict[str, Any]]:
    """조회마다 답에 썼는지 (12/08 세진: 최종 답에 쓴 값만 보이게, 헛돈 조회는 접어 둔다).
    코드만 본다 — 결과 칸의 숫자가 답 글에 나오거나, 그래프 · 결과끼리 계산이 그 조회를 썼으면
    '썼음'. 답에 숫자가 하나도 맞지 않으면(반올림해 쓴 답 등) 아무것도 접지 않는다"""
    said = _numbers_in(answer)
    cited: set[str] = set()
    numbers: dict[str, set[str]] = {}
    for o in observations:
        if o.get("tool") == "make_chart":
            cited |= {i for i in o.get("sources") or [] if isinstance(i, str)}
        elif o.get("tool") == "combine":
            cited |= {i.split("#")[0] for i in o.get("inputs") or [] if isinstance(i, str)}
        elif o.get("tool") == "query_statistics":
            texts = [
                c.get("text") or "" for r in o.get("results") or [] for c in r.get("cells") or []
            ]
            # 한 자리 정수(순위 · 개수)는 우연히 맞기 쉬워 뺀다
            numbers[o["id"]] = {
                n for n in _numbers_in(" ".join(texts)) if not (n.isdigit() and int(n) < 10)
            }
    lookups = [p for p in items if p.get("kind") == "lookup"]
    used = {p["id"] for p in lookups if p["id"] in cited or numbers.get(p["id"], set()) & said}
    if not used:
        return items
    return [{**p, "used": p["id"] in used} if p.get("kind") == "lookup" else p for p in items]


def _ref_line(ref: str, cell: dict[str, Any] | None) -> str:
    if not cell:
        return ref
    period = cell.get("period")
    when = (
        f"{period // 100}년 {period % 100}월"
        if isinstance(period, int) and period > 9999
        else f"{period}년"
        if period
        else ""
    )
    where = " · ".join(str(x) for x in (cell.get("region"), when) if x)
    return f"{ref} ({where} = {cell.get('text')})" if where else f"{ref} ({cell.get('text')})"


def _reused(observations: list[dict[str, Any]], state: dict[str, Any]) -> list[dict[str, Any]]:
    """이번 턴에 차트(make_chart sources) · 계산(combine inputs 의 ref 'S6#3')으로 다시 쓴
    앞 턴 조회 결과 (12/07 세진: '출생아 수랑 혼인 건수도 같이'에서 출생아 수는 앞 턴 결과로
    그렸는데, 답 쓰기에는 그 값이 없어 표로 못 보이고 출처에도 앞 턴 표가 빠짐).
    이번 턴에 조회한 결과는 빼고, 이 대화에 남아 있는 결과만"""
    now = {o["id"] for o in observations if o.get("tool") == "query_statistics"}
    ids: list[str] = []
    for o in observations:
        if o.get("error"):
            continue
        if o.get("tool") == "make_chart":
            ids += [i for i in o.get("sources") or [] if isinstance(i, str)]
        elif o.get("tool") == "combine":
            ids += [i.split("#")[0] for i in o.get("inputs") or [] if isinstance(i, str)]
    kept = state.get("results") or {}
    return [
        kept[i] for i in dict.fromkeys(ids) if i not in now and i in kept and kept[i].get("obs")
    ]


def _from_history(
    route: router.Route, done: dict[str, Any] | None, checks: list[dict[str, Any]], answer: str
) -> bool:
    """이어 묻기에서 조회 · 계산 없이 앞 대화에 나온 값으로 답했는지 (12/07 세진: '둘 중 감소율이 더
    큰 곳은?'이 답은 맞는데 failed). 조회 담당이 되묻지 않고 끝냈고, 답 쓰기의 숫자 대조를
    통과했고(정형 문장 · 시험 표시로 바꾸지 않음), 답에 숫자가 있을 때만 — 숫자는 앞 대화에
    있던 것만 통과하므로, 값을 못 냈다는 말뿐인 답은 실패로 남는다"""
    if route.relation not in ("followup", "clarify_reply"):
        return False
    if not done or done.get("action") != "done":
        return False
    if any(c.get("fallback") or c.get("draft") for c in checks):
        return False
    # 값 숫자만 센다 — 연도 · 나이 · 개수(숫자 대조와 같은 FREE_AFTER)는 값이 아니다
    return any(not FREE_AFTER.match(answer[m.end() :]) for m in NUMBER.finditer(answer))


def _status(
    route: str,
    lookups: list[dict[str, Any]],
    observations: list[dict[str, Any]] | None = None,
    from_history: bool = False,
) -> str:
    if route != "numeric":
        return route
    if any(o.get("status") == "answered" for o in lookups):
        return "ok"
    if not lookups and from_history:
        return "ok"
    # 이번 턴에 조회 없이 앞 턴 값으로 계산(combine)만 해서 결과가 나왔으면 성공
    # (12/07: 자연증가 이어 묻기가 답은 맞는데 failed 로 보임)
    if not lookups and any(
        o.get("tool") == "combine" and o.get("text") and not o.get("error")
        for o in observations or []
    ):
        return "ok"
    return (lookups[-1].get("status") if lookups else None) or "failed"


def _fallback(observations: list[dict[str, Any]], keep: list[str] | None = None) -> str:
    """LLM 답이 없거나 숫자 대조에 두 번 걸림: 엔진 결과를 정형 문장으로 (지어내지 않음).
    keep 이 근거 id 를 하나라도 가리키면 그것만 나열한다 (12/09: 서울 노령화지수 — 조회 담당이
    버린 '천 명당' 계산까지 답에 나열됐음)"""
    ids = set(keep or []) & {o.get("id") for o in observations}
    lines = []
    for o in observations:
        if ids and o.get("id") not in ids:
            continue
        if o.get("tool") == "query_statistics" and o.get("results"):
            for r in o["results"]:
                cells = "; ".join(f"{c['where']} {c['text']}" for c in r["cells"][:8])
                lines.append(f"{r['label']}: {cells}")
        if o.get("tool") == "combine" and o.get("text"):
            lines.append(f"{o.get('label') or '계산'}: {o['text']} ({o.get('how')})")
    return "\n".join(lines) or "죄송합니다. 이 질문은 지금 답하지 못했습니다."
