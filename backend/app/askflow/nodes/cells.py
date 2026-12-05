"""칸 고르기 노드 (결정 F1~F3, 설계초안 2-1 '값마다 표 찾기').

계획의 값마다 실제 표 · 칸(DB 코드)을 고른다.
시점은 고르지 않는다 (계획의 시점 꼴을 compute 가 푼다).
  a 값의 힌트 표(계획의 values[].table, 후보 안일 때) 또는 고른 표
  b 남은 값 → 다음 후보 표 5개에 동시에
  c 그래도 남은 값 하나씩 → 그 값만으로 검색어를 다시 써서 검색 → 표 고르기 → 칸 고르기
  d 그래도 남으면 missing (지어내지 않음)
LLM이 고른 칸 이름은 코드로 바꾸고, 목록에 없거나 fetch.check 에 걸리면 이유를 보여 주고 한 번 다시
고르게 한다. 실험: multi_table_resolve.py (27문항, 답 나옴 9 · 일부 12 · 실패 6).
"""

import asyncio
import json
from datetime import date
from typing import Any

from app.askflow import prompts, table_detail
from app.askflow.exec import catalog
from app.askflow.exec.fetch import CellSpec, check
from app.askflow.llm import chat_json
from app.askflow.state import AskState

SCHEMA = {"type": "object", "properties": {"values": {"type": "array"}}, "required": ["values"]}
REWRITE_SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string"}},
    "required": ["query"],
}
RETRIES = 1  # 칸 이름 · 검사 오류로 다시 고르기
STALE_YEARS = 3  # 최신을 묻는데 표의 마지막 해가 올해 − 3 보다 이전이면 다른 표 (12/05)


def value_text(v: dict) -> str:
    bd = v.get("breakdown") or {}
    region = json.dumps(v.get("region"), ensure_ascii=False)
    parts = [f"{v.get('id')}: {v.get('measure')}", f"지역 {region}"]
    if bd:
        parts.append(f"나눔 {json.dumps(bd, ensure_ascii=False)}")
    return " · ".join(parts)


def calc_text(plan: dict) -> str:
    """칸 고르기에 보여 줄 계산: 값이 합의 일부 · 분모 등 어느 몫인지 알게 한다
    (질문 전체의 뜻을 값 하나에 덧씌워 맞는 표를 버리던 문제, 12/05)."""
    lines = [
        f"- {m.get('name')} = {m.get('formula')}"
        for m in plan.get("metrics") or []
        if isinstance(m, dict)
    ]
    lines += [
        f"- {s.get('id')} = {s.get('op')}({', '.join(s.get('in') or [])})"
        for s in plan.get("steps") or []
        if isinstance(s, dict)
    ]
    return "\n".join(lines)


def stale(tbl_id: str, period: Any, today: date) -> str | None:
    """최신을 묻는데 표 자료가 오래전에 끝났으면 이유 (점검: 2011년에 끝난 표로 '최신'을 읽음)"""
    specs = period if isinstance(period, list) else [period]
    if not any(isinstance(p, dict) and p.get("kind") == "latest" for p in specs):
        return None
    have = catalog.periods(tbl_id)
    years = [p for se in ("A", "F") for p in have.get(se, ())]
    years += [p // 100 for se in ("M", "Q") for p in have.get(se, ())]
    last = max(years, default=None)
    if last is not None and last < today.year - STALE_YEARS:
        return (
            f"최신을 묻는데 이 표 자료는 {last}년에 끝남 — 더 최근 자료가 있는 다른 표에서 찾을 것"
        )
    return None


def to_spec(tbl_id: str, ans: dict, value: dict) -> tuple[CellSpec | None, list[str]]:
    """LLM 답(이름) → CellSpec(코드). 못 바꾸면 이유 목록"""
    axes = {a.dim: a for a in catalog.axes(tbl_id)}
    by_name = {a.name: a for a in axes.values() if a.dim}
    errors: list[str] = []

    def code(axis: catalog.Axis, name: str) -> int | None:
        hits = [c for c in axis.codes if name in (c.path, c.name)]
        if not hits and name.endswith(")") and "(" in name:  # 표 설명이 붙인 단위 "인구(명)"
            bare = name[: name.rindex("(")].strip()
            hits = [c for c in axis.codes if bare in (c.path, c.name)]
        if len(hits) == 1:
            return hits[0].key
        exact = [c for c in hits if c.path == name]
        if len(exact) == 1:
            return exact[0].key
        why = "없음" if not hits else "여럿 — 경로로 쓸 것"
        errors.append(f"축 '{axis.name}'의 칸 '{name}': {why}")
        return None

    items = axes.get(0)
    item = None
    if items:
        item = (
            code(items, ans.get("item") or "")
            if ans.get("item") or len(items.codes) != 1
            else items.codes[0].key
        )
    chosen: dict[int, list[int]] = {}
    for name, cells in (ans.get("axes") or {}).items():
        axis = by_name.get(name)
        if axis is None:
            errors.append(f"축 '{name}'은 이 표에 없음 (축: {', '.join(by_name)})")
            continue
        keys = [code(axis, c) for c in (cells if isinstance(cells, list) else [cells])]
        chosen[axis.dim] = [k for k in keys if k is not None]
    each = None
    if isinstance(ans.get("each"), list):
        each = {by_name[n].dim for n in ans["each"] if n in by_name}
    roles = {}
    for name, role in (ans.get("roles") or {}).items():
        for axis in by_name.values():
            k = next((c.key for c in axis.codes if name in (c.name, c.path)), None)
            if k is not None:
                roles[k] = role
    if errors or item is None:
        return None, errors or ["항목을 고르지 않음"]
    spec = CellSpec(
        tbl_id,
        item,
        chosen,
        value.get("period") or {"kind": "latest"},
        kind=value.get("unit_kind") or "count",
        each=each,
        roles=roles,
    )
    errs = check(spec)
    if not errs and (old := stale(tbl_id, spec.period, date.today())):
        errs = [old]
    return (None, errs) if errs else (spec, [])


def focus_lines(tbl_id: str, values: list[dict]) -> list[str]:
    """칸이 많아 표 설명에서 가장 아래 단계(읍면동 등)를 생략한 지역 축:
    값이 말한 지역 아래 칸만 펼친다 (점검 R8)."""
    names: set[str] = set()
    for v in values:
        r = v.get("region")
        if isinstance(r, dict):
            names.update(n for n in r.get("names") or [] if isinstance(n, str))
            if isinstance(r.get("within"), str):
                names.add(r["within"])
    out = []
    for a in catalog.axes(tbl_id):
        if a.is_region and len(a.codes) > table_detail.MAX_AXIS and names:
            hit = [c.path for c in a.codes if any(n in c.path for n in names)]
            if hit:
                out.append(f"[{a.name}: 값이 말한 지역의 칸] " + ", ".join(hit[:300]))
    return out


async def ask_table(
    question: str, tbl_id: str, values: list[dict], calc: str = ""
) -> tuple[dict[str, dict], list[str]]:
    """표 하나에 값 여러 개를 묻는다 → ({값 id: {spec, changed, why, table}}, 못 찾은 이유)"""
    desc = await asyncio.to_thread(table_detail.detail, tbl_id)
    if not desc:
        return {}, [f"{tbl_id}: 표 정보 없음"]
    extra = await asyncio.to_thread(focus_lines, tbl_id, values)
    if extra:
        desc += "\n" + "\n".join(extra)
    base = (
        f"질문: {question}\n\n찾을 값:\n"
        + "\n".join(value_text(v) for v in values)
        + (f"\n\n[계산 계획] (값마다 이 계산에서 맡는 몫만 보고 판단)\n{calc}" if calc else "")
        + f"\n\n[표] {tbl_id}\n{desc}"
    )
    found: dict[str, dict] = {}
    todo = {v["id"]: v for v in values}
    feedback = ""
    for _ in range(RETRIES + 1):
        res = await chat_json(
            prompts.load("cells"), base + feedback, SCHEMA, effort="low", max_tokens=6000
        )
        problems: list[str] = []
        notes: list[str] = []
        for ans in res.data.get("values") or []:
            vid = ans.get("id") if isinstance(ans, dict) else None
            if vid not in todo:
                continue
            if not ans.get("found"):
                notes.append(f"{vid}: 없음 — {ans.get('why', '')}")
                continue
            spec, errs = await asyncio.to_thread(to_spec, tbl_id, ans, todo[vid])
            if spec:
                found[vid] = {
                    "table": tbl_id,
                    "spec": spec,
                    "changed": ans.get("changed"),
                    "why": ans.get("why", ""),
                }
                todo.pop(vid)
            else:
                problems.append(f"- {vid}: " + "; ".join(errs))
        if not problems or not todo:
            break
        feedback = "\n\n[앞 답의 문제 — 고쳐서 다시]\n" + "\n".join(problems)
    return found, notes + problems


async def cells(state: AskState) -> dict[str, Any]:
    from app.askflow.nodes import pick as pick_node  # 순환 import 피함
    from app.askflow.nodes import search as search_node

    question = state["route"]["question_full"]
    plan = state["plan"]
    pick = state["pick"]
    values = [v for v in plan.get("values") or [] if isinstance(v, dict) and v.get("id")]
    allowed = [pick["tbl_id"], *(pick.get("fallback") or [])]
    found: dict[str, dict] = {}
    log: list[dict] = []
    calc = calc_text(plan)

    # a 힌트 표 또는 고른 표 (표가 다르면 동시에)
    groups: dict[str, list[dict]] = {}
    for v in values:
        t = v.get("table") if v.get("table") in allowed else pick["tbl_id"]
        groups.setdefault(t, []).append(v)
    got = await asyncio.gather(*(ask_table(question, t, vs, calc) for t, vs in groups.items()))
    for t, (g, notes) in zip(groups, got, strict=True):
        found.update({k: {**x, "round": "a"} for k, x in g.items()})
        log.append({"round": "a", "table": t, "found": sorted(g), "notes": notes})

    # b 다음 후보 표 (동시에), 후보 순서대로 먼저 찾은 표 · 조건 그대로를 우선
    left = [v for v in values if v["id"] not in found]
    nxt = [t for t in pick.get("fallback") or [] if t not in groups]
    if left and nxt:
        got = await asyncio.gather(*(ask_table(question, t, left, calc) for t in nxt))
        for t, (g, notes) in zip(nxt, got, strict=True):
            for k, x in g.items():
                cur = found.get(k)
                better = cur and cur["round"] == "b" and cur.get("changed") and not x.get("changed")
                if cur is None or better:
                    found[k] = {**x, "round": "b"}
            log.append({"round": "b", "table": t, "found": sorted(g), "notes": notes})

    # c 남은 값마다 다시 검색
    for v in [v for v in values if v["id"] not in found]:
        rw = await chat_json(
            prompts.load("values_rewrite"), value_text(v), REWRITE_SCHEMA, effort="off"
        )
        query = (rw.data.get("query") or v.get("measure") or "").strip()
        sub: dict = {
            "route": {"question_full": query, "route": "numeric"},
            "notices": [],
            "trace": [],
        }
        sub.update(await search_node.search(sub))
        sub["route"]["question_full"] = f"{value_text(v)} (원래 질문: {question})"
        sub.update(await pick_node.pick(sub))
        t = sub["pick"]["tbl_id"]
        g, notes = await ask_table(question, t, [v], calc) if t else ({}, ["표 고르기 none"])
        if v["id"] in g:
            found[v["id"]] = {**g[v["id"]], "round": "c"}
        log.append(
            {
                "round": "c",
                "value": v["id"],
                "query": query,
                "table": t,
                "found": sorted(g),
                "notes": notes,
            }
        )

    missing = [v["id"] for v in values if v["id"] not in found]
    out = {"found": found, "missing": missing, "log": log}
    return {
        "cells": out,
        "trace": [*state.get("trace", []), {"node": "cells", "missing": missing, "log": log}],
    }
