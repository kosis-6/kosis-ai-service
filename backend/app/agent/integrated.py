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

from app.agent import basis, chart_tool, easter, regions, result_evidence, router
from app.agent import combine as combine_tool
from app.askflow import engine, follow, llm, provenance
from app.askflow.calculation_evidence import for_result
from app.askflow.nodes import plan as askflow_plan
from app.prompts import integrated as prompt
from app.services.llm import llm_json
from app.services.observability import progress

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
        for result in turn.get("calculated") or []:
            if result["id"] in state["results"]:
                lines.append(f"  (계산 {result['id']}: {result['label']} {result['text']})")
        lines.append(f"챗봇: {turn['answer'][:ANSWER_CHARS]}")
    return "\n".join(lines) or "(첫 질문)"


# ── 도구 ──────────────────────────────────────────────────────────────


def _observe_lookup(rid: str, text: str, b: dict[str, Any], state: dict) -> dict[str, Any]:
    """B → LLM 에 보여 줄 관찰. 값마다 ref(S1#1)를 붙여 combine 이 쓸 수 있게."""
    obs = {"id": rid, "tool": "query_statistics", "input": text, **b}
    n = 0
    shown = []
    for r in b.get("results") or []:
        calculation = for_result(r["from"], b.get("calculation") or {})
        used_tables = {item["table"] for item in calculation.get("inputs", {}).values()}
        cards = b.get("source_cards") or []
        if used_tables:
            cards = [card for card in cards if card.get("tbl_id") in used_tables]
        cells = []
        for c in r["cells"]:
            n += 1
            ref = f"{rid}#{n}"
            state["refs"][ref] = {
                **c,
                "from": r["from"],
                "unit": r.get("unit"),
                "where": f"{r['label']} {c['where']}",
                "source_cards": cards,
                "sources": [card["name"] for card in cards] if cards else b.get("sources") or [],
                "calculation": calculation,
            }
            cells.append({"ref": ref, "where": c["where"], "text": c["text"]})
        shown.append({**r, "cells": cells})
    if shown:
        obs["results"] = shown
    return obs


def _keep_result(
    state: dict,
    rid: str,
    label: str,
    shown: list[dict],
    raw: list[str],
    obs: dict | None = None,
    *,
    ranks: dict[str, str] | None = None,
    record: dict | None = None,
) -> None:
    """obs: 도구 관찰 — 다음 턴에 차트 · 계산으로 다시 쓰면 답 근거 · 출처에 넣는다 (_reused).
    ranks: 순위 결과 → 그 입력 (그래프는 순위 숫자 대신 입력 값을 순위 순서로, chart_tool).
    record: '이렇게 구했어요' 기록 — 다음 턴에 이 결과를 다시 쓰면 그 턴에도 보인다 (_provenance)"""
    kept = state["results"]
    kept[rid] = {"shown": shown, "label": label, "raw": raw, "obs": obs}
    if ranks:
        kept[rid]["ranks"] = ranks
    if record:
        kept[rid]["provenance"] = record
    if len(kept) > RESULTS_KEPT:
        kept.pop(next(iter(kept)))


def _definitions(term: str) -> list[dict[str, Any]]:
    from app.core.stats_db import rows
    from app.services.statistics import indicators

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
            out, problem = combine_tool.run(call, state["refs"])
            if out is None:
                return {
                    "id": rid,
                    "tool": tool,
                    "inputs": call.get("inputs"),
                    "error": problem,
                }, None
            obs = result_evidence.combined(rid, call, out, state["refs"])
            cell = obs["results"][0]["cells"][0]
            state["refs"][rid] = {
                **out,
                **cell,
                "from": rid,
                "period": out["period"],
                "where": obs["label"],
                **{k: obs[k] for k in ("sources", "source_cards", "calculation")},
            }
            _keep_result(state, rid, obs["label"], obs["results"], [], obs)
            state["results"][rid]["combined"] = True
            return obs, None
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
            st = await engine.lookup(text, state.get("context"))
            obs = _observe_lookup(rid, text, engine.result(st), state)
            shown = (st.get("facts") or {}).get("shown") or []
            if shown:
                raw = list(((st.get("facts") or {}).get("values") or {}).keys())
                _keep_result(
                    state,
                    rid,
                    obs.get("restated") or text,
                    shown,
                    raw,
                    obs,
                    ranks=chart_tool.rank_inputs((st.get("plan") or {}).get("steps")),
                    record=provenance.build(st),
                )
                obs["chartable"] = chart_tool._engine_chart(state["results"][rid]) is not None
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
    from app.services.llm.hcx_client import HcxError

    for wait in RATE_WAITS:  # HCX 요청 한도(429): 기다렸다가 다시
        try:
            text = await llm._call_hcx(messages, schema, MAX_TOKENS)  # noqa: SLF001
            return llm_json.loads(text)[0], f"{llm.HCX_MODEL} (Qwen 실패)"
        except HcxError as e:
            if ("429" not in str(e) and "Too many" not in str(e)) or wait is None:
                raise
            await asyncio.sleep(wait)
    return None, ""


async def _write(user: str, qwen_first: bool = False) -> tuple[str, str]:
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
                prompt.writer_system(), user, prompt.WRITER_SCHEMA, "low", WRITER_TOKENS
            )
            return str(llm.parse_json(text).get("answer") or ""), WRITER_MODEL
        except Exception as e:  # noqa: BLE001 — 연결 · 거절 · JSON 아님 모두 Qwen 으로
            logger.warning("답 쓰기 Sonnet 실패 → Qwen: %s", e)
    res = await llm.chat_json(
        prompt.writer_system(), user, prompt.WRITER_SCHEMA, max_tokens=WRITER_TOKENS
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
    fixed: str | None = None,
) -> tuple[dict[str, Any] | None, list[dict], dict[str, Any], list[dict]]:
    """수치 갈래: 조회 담당(Qwen)이 지역 확인 · 질문 정리 · 엔진 호출. 답은 쓰지 않는다.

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
            + f"## 지금 사용자 말\n{question}",
        },
    ]
    observations: list[dict[str, Any]] = []
    engine_states: dict[str, Any] = {}
    steps: list[dict[str, Any]] = []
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
            | {k: decision.get(k) for k in ("thought", "action", "calls", "ask", "reuse_sources")}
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
        ("근거: 앞 턴 조회 결과 (이번 턴에 차트 · 계산으로 다시 씀)", "earlier"),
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
) -> tuple[dict[str, Any], dict[str, Any]]:
    """조회 근거로 답을 쓰고 검사한 뒤 응답과 대화 기록을 만든다."""
    state["drawn"] = []
    evidence: dict[str, Any] = {}
    observations: list[dict[str, Any]] = []
    engine_states: dict[str, Any] = {}
    steps: list[dict[str, Any]] = []
    asked = False
    done: dict[str, Any] | None = None
    reused: list[dict[str, Any]] = []  # 이번 턴에 차트 · 계산으로 다시 쓴 앞 턴 결과 (_reused)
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
            question, route.relation, state, fixed=fixed
        )
        evidence["asked"] = [
            {"id": o["id"], "input": o.get("input"), "restated": o.get("restated")}
            for o in observations
            if o.get("tool") == "query_statistics"
        ]
        evidence["observations"] = observations
        reused = _reused(observations, state, _history_sources(route, done, observations))
        if reused:
            evidence["earlier"] = reused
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
        # 값을 낸 답에는 사용한 조사 기준과 다른 집계 기준을 안내한다.
        card, basis_record = await basis.note(pick, engine_states)
        if basis_record.get("mismatch") and evidence.get("basis"):
            surveys = ", ".join(basis_record["surveys"])
            evidence["basis"]["주의"] = (
                f"값이 나온 표는 정한 기준과 다른 조사({surveys})입니다. "
                "값을 정한 기준 이름으로 부르지 말고, 값이 나온 조사 이름대로 쓸 것"
            )

    progress.now("답변 정리")
    user = _writer_input(question, route, state, evidence)
    # 앞 턴 결과도 이번 답의 근거 — 결과 참조(facts) · 출처 · 보고서 조회 결과에 함께
    grounds = [*observations, *reused]
    answer, writer_model, checks = await _write_checked(
        user,
        grounds,
        verify_facts=not asked,
        qwen_first=route.route == "chat",
        question=question,
    )
    if not asked and (notes := result_evidence.calculation_notes(observations)):
        answer = answer.rstrip() + "\n\n**계산 기준**\n" + "\n".join(f"- {note}" for note in notes)

    if card:
        answer = answer.rstrip() + "\n\n" + card

    sources = list(
        dict.fromkeys(
            s
            for o in grounds
            if o.get("tool") in {"query_statistics", "combine"}
            for s in o.get("sources") or []
        )
    )
    answer = with_sources(answer, sources, asked, screen)
    lookups = [o for o in observations if o.get("tool") == "query_statistics"]
    full_lookups = _full_lookups(grounds, state)
    turn = {
        "user": question,
        "answer": answer,
        "asked": asked,
        # 되물은 보기 — 다음 턴에 사용자가 그 보기를 골랐는지 코드가 본다 (_picked_option)
        "options": [str(o) for o in (evidence.get("ask") or {}).get("options") or []]
        if asked
        else [],
        "calculated": [
            {k: o[k] for k in ("id", "label", "text")}
            for o in observations
            if o.get("tool") == "combine" and o.get("results")
        ],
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
            route.route,
            lookups,
            observations,
            from_history=not observations and _from_history(checks, reused),
        ),
        "answer": answer,
        "full_answer": True,
        "sources": [{"name": s} for s in sources],
        "source_cards": result_evidence.source_cards(grounds),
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
            "calculations": [lookup for lookup in full_lookups if lookup.get("calculation")],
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
        out["lookups"] = full_lookups
        out["provenance"] = _mark_used(
            _provenance(observations, engine_states, reused, state), observations, answer
        )
    return out, turn


async def _write_checked(
    user: str,
    observations: list[dict[str, Any]],
    *,
    verify_facts: bool = True,
    qwen_first: bool = False,
    question: str = "",
) -> tuple[str, str, list[dict[str, Any]]]:
    """같은 조회 근거로 문장을 한 번 다시 쓰고, 실패하면 코드 답변을 쓴다."""
    facts = result_evidence.statements(observations) if verify_facts else {}
    short = result_evidence.values(observations) if facts else {}
    meant = result_evidence.meanings(observations) if facts else {}
    # 글에 써도 되는 숫자: 질문과 참조의 뜻에 있는 것 ('1인 가구', '최근 5년')
    allowed = "\n".join([question, *meant.values()])
    if facts:
        user += prompt.RESULT_REFERENCES.format(
            refs="\n".join(f"- [[{ref}]] = {meant.get(ref) or ref}" for ref in facts)
        )
    # 잡담은 Qwen 이 먼저 쓴다 (_write). 가짜 _write(user) 를 깨지 않게 잡담일 때만 넘긴다
    answer, writer_model = await (_write(user, qwen_first=True) if qwen_first else _write(user))
    if not answer.strip():
        return _fallback(observations), writer_model, [{"empty_answer": True, "fallback": True}]
    if facts:
        checks = result_evidence.validate_draft(answer, facts, allowed)
        if not checks:
            refs = result_evidence.REFERENCE.findall(answer)
            return (
                result_evidence.render_draft(answer, facts, short),
                writer_model,
                [{"refs": refs}],
            )
        revised, writer_model = await _write(user + "\n\n## 다시 작성할 이유\n" + "\n".join(checks))
        revised_errors = result_evidence.validate_draft(revised, facts, allowed)
        if revised_errors:
            return (
                _fallback(observations),
                writer_model,
                [{"evidence": checks}, {"evidence": revised_errors, "fallback": True}],
            )
        refs = result_evidence.REFERENCE.findall(revised)
        return (
            result_evidence.render_draft(revised, facts, short),
            writer_model,
            [{"evidence": checks}, {"refs": refs}],
        )
    bad = unsupported_numbers(answer, user)
    checks: list[dict[str, Any]] = []
    if bad:  # 숫자 대조: 이유를 붙여 한 번만 다시, 그래도면 엔진 결과로 만든 정형 문장
        checks.append({"unsupported_numbers": bad})
        answer2, writer_model = await _write(
            user + prompt.NUMBER_FIX.format(answer=answer, numbers=", ".join(bad))
        )
        bad = unsupported_numbers(answer2, user)
        if bad or not answer2.strip():
            checks.append({"unsupported_numbers": bad, "fallback": True})
            answer2 = _fallback(observations)
        answer = answer2
    return answer, writer_model, checks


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
        if o.get("tool") not in {"query_statistics", "combine"} or not o.get("results"):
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
            keep = ("from", "label", "unit", "more", "method")
            results.append({k: r[k] for k in keep if k in r} | {"cells": cells})
        out.append(
            {
                "id": o["id"],
                "tool": o["tool"],
                "input": o.get("input"),
                "restated": o.get("restated"),
                "results": results,
                "sources": o.get("sources") or [],
                **({"calculation": o["calculation"]} if o.get("calculation") else {}),
            }
        )
    return out


def _provenance(
    observations: list[dict[str, Any]],
    engine_states: dict[str, Any],
    reused: list[dict[str, Any]],
    state: dict[str, Any],
) -> list[dict[str, Any]]:
    """'이렇게 구했어요' 칸 (12/07 세진): 조회마다 엔진이 필요하다고 본 값 · 고른 표와 칸 · 연산,
    대화 계층의 계산(combine), 이번 턴에 다시 쓴 앞 턴 결과. 모두 코드가 남긴 기록 그대로.
    reused: _reused 가 준 앞 턴 조회의 관찰 — 기록은 결과 보관 칸(state['results'])에 있다"""
    refs = state.get("refs") or {}
    out = []
    for o in observations:
        if o.get("error"):
            continue
        if o.get("tool") == "query_statistics" and (st := engine_states.get(o["id"])):
            if got := provenance.build(st):
                out.append({"id": o["id"], "kind": "lookup", **got})
        elif o.get("tool") == "combine" and o.get("text"):
            # 입력은 결과 이름(LLM) 없이 칸의 지역 · 시점 · 값으로 (refs 는 엔진이 낸 칸)
            inputs = (o.get("calculation") or {}).get("inputs") or {}
            out.append(
                {
                    "id": o["id"],
                    "kind": "combine",
                    "op_ko": combine_tool.OPS.get(o.get("op"), o.get("op")),
                    "inputs": [_ref_line(r, refs.get(r)) for r in inputs],
                    "text": o["text"],
                }
            )
    kept = state.get("results") or {}
    for o in reused:
        if record := (kept.get(o.get("id")) or {}).get("provenance"):
            out.append({"id": o["id"], "kind": "earlier", **record})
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
            cited |= {i for i in o.get("used_sources") or [] if isinstance(i, str)}
        elif o.get("tool") == "combine":
            inputs = (o.get("calculation") or {}).get("inputs") or {}
            cited |= {i.split("#")[0] for i in inputs}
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


def _reused(
    observations: list[dict[str, Any]], state: dict[str, Any], selected: list[str] | None = None
) -> list[dict[str, Any]]:
    """이어 묻기 답변, 차트, 계산에 쓰인 이 대화의 앞 턴 결과만 가져온다."""
    now = {o.get("id") for o in observations}
    ids = list(selected or [])
    for o in observations:
        if o.get("error"):
            continue
        if o.get("tool") == "make_chart":
            ids.extend(o.get("used_sources") or [])
        elif o.get("tool") == "combine":
            inputs = (o.get("calculation") or {}).get("inputs") or {}
            ids += [ref.split("#")[0] for ref in inputs]
    kept = state.get("results") or {}
    return [
        kept[i]["obs"]
        for i in dict.fromkeys(ids)
        if i not in now and (kept.get(i) or {}).get("obs")
    ]


def _history_sources(route: router.Route, done: dict | None, observations: list[dict]) -> list[str]:
    """조회 담당이 이어 묻기의 근거로 선택한 앞 조회 id를 읽는다."""
    if observations or route.relation not in ("followup", "clarify_reply"):
        return []
    if not done or done.get("action") != "done":
        return []
    ids = done.get("reuse_sources")
    return [ref for ref in ids if isinstance(ref, str)] if isinstance(ids, list) else []


def _from_history(checks: list[dict[str, Any]], reused: list[dict[str, Any]]) -> bool:
    """검증을 통과한 답변의 참조가 앞 조회의 실제 결과와 연결될 때 성공으로 기록한다."""
    refs = result_evidence.statements(reused)
    return any(ref in refs for check in checks for ref in check.get("refs") or [])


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


def _fallback(observations: list[dict[str, Any]]) -> str:
    """LLM 답이 없거나 숫자 대조에 두 번 걸림: 엔진 결과를 정형 문장으로 (지어내지 않음)"""
    lines = []
    for o in observations:
        if o.get("tool") == "query_statistics":
            missing = list(o.get("missing") or [])
            for result in o.get("results") or []:
                cells = "; ".join(f"{c['where']} {c['text']}" for c in result["cells"][:8])
                if cells:
                    lines.append(f"{result['label']}: {cells}")
                missing.extend(result.get("missing") or [])
            names = _value_names(o)
            if changes := _readable_notes(o.get("changed") or [], names):
                lines.append("조건을 바꾼 점: " + " · ".join(changes))
            if missing := _readable_notes(missing, names):
                lines.append("구하지 못한 값: " + " · ".join(missing))
        if o.get("tool") == "combine" and o.get("text"):
            lines.append(f"{o.get('label') or '계산'}: {o['text']} ({o.get('how')})")
    return "\n".join(lines) or "죄송합니다. 이 질문은 지금 답하지 못했습니다."


_NOTE_ID = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*):\s*(.+)$")


def _value_names(o: dict[str, Any]) -> dict[str, str]:
    """계획의 값 이름(dog_only 같은 내부 id) → 사람이 읽을 이름 (결과 이름 · 계산 재료 이름)"""
    names = {
        k: v.get("label")
        for k, v in ((o.get("calculation") or {}).get("inputs") or {}).items()
        if isinstance(v, dict) and v.get("label")
    }
    names.update(
        {r["from"]: r["label"] for r in o.get("results") or [] if r.get("from") and r.get("label")}
    )
    return names


def _readable_notes(notes: list[str], names: dict[str, str]) -> list[str]:
    """비상 답의 조건 변경 · 누락 글에서 내부 id 를 숨긴다 (12/08: 'dog_only: …'가 화면에 나옴).
    같은 내용이 값마다 되풀이되면 한 번만"""
    by_text: dict[str, list[str]] = {}
    for note in notes:
        m = _NOTE_ID.match(note)
        if m and (m[1] in names or m[1].islower()):
            by_text.setdefault(m[2], []).append(names.get(m[1]) or "")
        else:
            by_text.setdefault(note, [])
    out = []
    for text, who in by_text.items():
        who = [w for w in dict.fromkeys(who) if w]
        # 한 값에만 해당하면 그 값 이름을 붙이고, 여러 값에 같은 내용이면 내용만 한 번
        out.append(f"{text} ({who[0]})" if len(who) == 1 else text)
    return out
