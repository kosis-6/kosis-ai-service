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
from app.askflow.plan import period as P
from app.askflow.state import AskState

# 값 하나의 모양을 스키마로 정한다 (12/05: axes 안에 each · roles · why 를 넣어 표를 버린 일).
# 생성 단계에서 지키게 할 뿐, 받은 것을 고치지 않는다
NAMES = {"type": "array", "items": {"type": "string"}}
VALUE_SCHEMA = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "found": {"type": "boolean"},
        "why": {"type": "string"},
        "item": {"type": ["string", "array", "null"], "items": {"type": "string"}},
        "each": {"type": ["array", "null"], "items": {"type": "string"}},
        "roles": {"type": "object", "additionalProperties": {"type": "string"}},
        "changed": {"type": ["string", "null"]},
        "unit": {"type": ["string", "null"]},
        "axes": {"type": "object", "additionalProperties": NAMES},  # 긴 목록은 맨 끝
    },
    "required": ["id", "found", "why", "each"],  # each 는 매번 정하게 (빠지면 칸이 더해짐, 12/05)
}
SCHEMA = {
    "type": "object",
    "properties": {"values": {"type": "array", "items": VALUE_SCHEMA}},
    "required": ["values"],
}
REWRITE_SCHEMA = {
    "type": "object",
    "properties": {"query": {"type": "string"}},
    "required": ["query"],
}
RETRIES = 1  # 칸 이름 · 검사 오류로 다시 고르기


def value_text(v: dict) -> str:
    bd = v.get("breakdown") or {}
    region = json.dumps(v.get("region"), ensure_ascii=False)
    # 시점은 보여 주지 않는다: 칸 고르기가 "그 연도가 없다"며 표를 버리던 문제(12/05). 시점 판단은
    # 코드가 한다 — 시점을 바꿔야 하면 임시로 두고 다른 표 먼저(period_gap),
    # 끝까지 없으면 가장 가까운 시점으로 바꾸고 밝힘(period.resolve)
    parts = [
        f"{v.get('id')}: {v.get('measure')}",
        f"종류 {v.get('unit_kind')}",
        f"지역 {region}",
        "시점은 코드가 표에 맞춤 (판단하지 말 것)",
    ]
    if bd:
        parts.append(f"나눔 {json.dumps(bd, ensure_ascii=False)}")
    if v.get("split"):
        parts.append("순위 · 상위를 매길 값 — 나누는 축의 칸은 each 로 칸마다 따로")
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


LEVELS = {"시도": 1, "시군구": 2, "읍면동": 3}


def expand(axis: catalog.Axis, token: str) -> list[int]:
    """'@시군구' · '@시군구:경기도' → 그 단계 칸 전부. 어느 축이든 '@가장아래'(맨 아래 칸 전부) ·
    '@아래:귀화'(그 칸 바로 아래 칸들).

    칸을 하나씩 나열하다 출력 한도에서 잘리던 문제(12/05 실행 13건 중 12건) 때문.
    단계는 경로 깊이로 본다 (일반구는 시 아래 한 단계 더 깊어 빠짐)."""
    level, _, parent = token[1:].partition(":")
    level, parent = level.strip(), parent.strip()
    if level == "가장아래":  # 어느 축이든: 아래 칸이 없는 칸 전부 (국가처럼 소계 아래 개별 칸)
        paths = [c.path for c in axis.codes]
        return [
            c.key
            for c in axis.codes
            if not any(p.startswith(c.path + " > ") for p in paths)
            and (not parent or c.path.startswith(parent + " > "))
        ]
    if level == "아래":  # 어느 축이든: 그 칸 바로 아래 칸들
        depth = next((c.path.count(" > ") for c in axis.codes if c.name == parent), None)
        return (
            [
                c.key
                for c in axis.codes
                if depth is not None
                and c.path.startswith(parent + " > ")
                and c.path.count(" > ") == depth + 1
            ]
            if parent
            else []
        )
    depth = LEVELS.get(level)
    if depth is None:
        return []
    out = []
    for c in axis.codes:
        if c.path.count(" > ") + 1 != depth:
            continue
        if parent and not c.path.startswith(parent.strip() + " > "):
            continue
        out.append(c.key)
    return out


def _near(axis: catalog.Axis, name: str, limit: int = 5) -> list[str]:
    """쓴 이름을 품거나 쓴 이름에 품기는 칸 이름 (띄어쓰기 무시) — 계약 검사 이유에 붙일 후보"""
    key = name.replace(" ", "")
    if len(key) < 2:
        return []
    out = []
    for c in axis.codes:
        n = c.name.replace(" ", "")
        if (key in n or n in key) and c.name not in out:
            out.append(c.name)
    return out[:limit]


def to_spec(tbl_id: str, ans: dict, value: dict) -> tuple[CellSpec | None, list[str]]:
    """LLM 답(이름) → CellSpec(코드). 못 바꾸면 이유 목록"""
    axes = {a.dim: a for a in catalog.axes(tbl_id)}
    by_name = {a.name: a for a in axes.values() if a.dim}
    errors: list[str] = []

    def code(axis: catalog.Axis, name: str) -> int | None:
        name = str(name)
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
        if not hits and (near := _near(axis, name)):
            # 고치지 않고 표의 실제 이름을 보여 준다 — 고르기는 LLM (12/06: 장래추계 표의
            # '중위 추계(기본 추계: …)'를 '중위 추계'로 써서 두 번 다 못 찾음)
            why += " — 이 축에서 이름이 비슷한 칸(그대로 옮겨 쓸 것): " + ", ".join(
                f"'{n}'" for n in near
            )
        errors.append(f"축 '{axis.name}'의 칸 '{name}': {why}")
        return None

    items = axes.get(0)
    item = None
    raw_item = ans.get("item")
    if isinstance(raw_item, list):  # 항목은 하나 — 목록이면 하나일 때만 받음
        raw_item = raw_item[0] if len(raw_item) == 1 else None
        if raw_item is None:
            errors.append("항목(item)은 하나만")
    if items:
        item = (
            code(items, raw_item or "") if raw_item or len(items.codes) != 1 else items.codes[0].key
        )
    chosen: dict[int, list[int]] = {}
    for name, cells in (ans.get("axes") or {}).items():
        axis = by_name.get(name)
        if axis is None:
            errors.append(f"축 '{name}'은 이 표에 없음 (축: {', '.join(by_name)})")
            continue
        keys: list[int | None] = []
        for c in cells if isinstance(cells, list) else [cells]:
            if isinstance(c, str) and c.startswith("@"):
                got = expand(axis, c)
                if not got:
                    errors.append(f"축 '{axis.name}'의 '{c}': 그 단계의 칸이 없음")
                keys += got
            else:
                keys.append(code(axis, c))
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
        unit=ans.get("unit")
        if isinstance(ans.get("unit"), str) and ans.get("unit").strip()
        else None,
    )
    errs = check(spec)
    return (None, errs) if errs else (spec, [])


def period_gap(spec: CellSpec) -> str | None:
    """이 표 · 항목에 값의 시점이 그대로 있나.

    없어서 가까운 시점으로 바꿔야 하면 그 설명 (대안 답변 후보).
    여러 해 범위에서 일부 해가 빠진 것(총조사 5년 주기 등)은 바꿈으로 보지 않는다."""
    have = {se: list(ps) for se, ps in catalog.periods(spec.table, spec.item).items()}
    specs = spec.period if isinstance(spec.period, list) else [spec.period]
    notes = []
    for p in specs:
        if not isinstance(p, dict):
            continue
        try:
            got = P.resolve(p, have, date.today())
        except ValueError:
            continue
        if got.changed:
            notes.append(got.changed)
        elif not got.periods:
            notes.append(f"{p.get('kind')}: 이 표에 시점 없음")
    return "; ".join(notes) or None


PICK_OPS = ("top_n", "bottom_n", "top_pct", "argmax", "argmin", "rank")


def split_needed(plan: dict) -> set[str]:
    """순위 · 상위를 매기는 연산에 바로 들어가는 값 id (칸마다 따로 있어야 함)"""
    return {
        i
        for s in plan.get("steps") or []
        if isinstance(s, dict) and s.get("op") in PICK_OPS
        for i in s.get("in") or []
    }


def summed_axes(spec: CellSpec) -> list[str]:
    """지역이 아닌 축에서 칸 여러 개를 하나로 더하게 된 축 이름 (계약 검사용)"""
    ax = {a.dim: a for a in catalog.axes(spec.table)}
    each = spec.each if spec.each is not None else {d for d, a in ax.items() if a.is_region}
    return [
        ax[d].name
        for d, codes in spec.axes.items()
        if d in ax and not ax[d].is_region and d not in each and len(codes) > 1
    ]


STALE_YEARS = 3  # 최신을 묻는데 표의 마지막 해가 올해 − 3 보다 이전이면 '잠정' (12/05 세진)


def stale_last_year(spec: CellSpec, today: date) -> int | None:
    """최신을 묻는데 이 표 · 항목 자료가 오래전에 끝났으면 그 마지막 해.

    버리지 않는다(세진 12/05): 잠정 후보로 두고 다른 표를 먼저 본 뒤, 더 최근 자료가 없으면
    이 값을 쓰고 '가장 최근 자료가 N년'을 밝힌다 (가까운 시점 처리와 같은 방식)."""
    specs = spec.period if isinstance(spec.period, list) else [spec.period]
    if not any(isinstance(p, dict) and p.get("kind") == "latest" for p in specs):
        return None
    have = catalog.periods(spec.table, spec.item)
    years = [p for se in ("A", "F") for p in have.get(se, ())]
    years += [p // 100 for se in ("M", "Q") for p in have.get(se, ())]
    last = max(years, default=None)
    return last if last is not None and last < today.year - STALE_YEARS else None


def _rank(x: dict) -> tuple[int, int]:
    return (1 if x.get("tentative") else 0, 1 if x.get("changed") else 0)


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
    notices: list[str] = []
    for _ in range(RETRIES + 1):
        res = await chat_json(
            prompts.load("cells"), base + feedback, SCHEMA, effort="low", max_tokens=10000
        )
        notices += res.notices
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
            if spec and todo[vid].get("split") and (merged := summed_axes(spec)):
                spec, errs = (
                    None,
                    [
                        f"이 값은 순위 · 상위를 매길 값인데 축 {merged}의 여러 칸을 하나로 더함"
                        " — 칸마다 따로 보려면 each 에 그 축을 넣을 것"
                    ],
                )
            if spec:
                gap = await asyncio.to_thread(period_gap, spec)
                last = await asyncio.to_thread(stale_last_year, spec, date.today())
                old = f"가장 최근 자료가 {last}년임 (이 표의 마지막 시점)" if last else None
                found[vid] = {
                    "table": tbl_id,
                    "spec": spec,
                    "changed": ans.get("changed") or old,
                    "why": ans.get("why", ""),
                    # 시점을 바꿔야 하거나 자료가 오래전에 끝났으면 임시 — 다른 표를 먼저 더 찾음
                    "tentative": gap or old,
                }
                todo.pop(vid)
            else:
                problems.append(f"- {vid}: " + "; ".join(errs))
        if not problems or not todo:
            break
        feedback = "\n\n[앞 답의 문제 — 고쳐서 다시]\n" + "\n".join(problems)
    for vid in todo:  # 답에서 아예 빠진 값도 이유를 남긴다
        if not any(n.startswith(f"{vid}:") or n.startswith(f"- {vid}:") for n in notes + problems):
            notes.append(f"{vid}: 답에 없음")
    if notices:
        notes.append("주의: " + " / ".join(sorted(set(notices))))
    return found, notes + problems


async def cells(state: AskState) -> dict[str, Any]:
    from app.askflow.nodes import pick as pick_node  # 순환 import 피함
    from app.askflow.nodes import search as search_node

    question = state["route"]["question_full"]
    plan = state["plan"]
    pick = state["pick"]
    split = split_needed(plan)
    values = [
        {**v, "split": v["id"] in split}
        for v in plan.get("values") or []
        if isinstance(v, dict) and v.get("id")
    ]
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

    def unsettled(v: dict) -> bool:
        """아직 못 찾았거나, 찾았어도 시점을 바꿔야 하는 임시 값.
        (12/05 세진: 가까운 시점은 마지막 수단 — 다른 표를 먼저 본다)"""
        cur = found.get(v["id"])
        return cur is None or bool(cur.get("tentative"))

    def keep_better(k: str, x: dict, rnd: str) -> None:
        """후보 순서대로 먼저 찾은 것을 두되, 시점 그대로 > 시점 바꿈, 조건 그대로 > 조건 바꿈"""
        cur = found.get(k)
        if cur is None or _rank(x) < _rank(cur):
            found[k] = {**x, "round": rnd}

    # b 다음 후보 표 (동시에): 못 찾은 값 + 시점을 바꿔야 했던 값
    left = [v for v in values if unsettled(v)]
    nxt = [t for t in pick.get("fallback") or [] if t not in groups]
    if left and nxt:
        got = await asyncio.gather(*(ask_table(question, t, left, calc) for t in nxt))
        for t, (g, notes) in zip(nxt, got, strict=True):
            for k, x in g.items():
                keep_better(k, x, "b")
            log.append({"round": "b", "table": t, "found": sorted(g), "notes": notes})

    # c 남은 값 · 아직 임시인 값마다 다시 검색
    for v in [v for v in values if unsettled(v)]:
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
            keep_better(v["id"], g[v["id"]], "c")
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
    warn = sorted({n[4:] for e in log for n in e.get("notes") or [] if n.startswith("주의: ")})
    return {
        "cells": out,
        "notices": [
            *state.get("notices", []),
            *[w for w in warn if w not in state.get("notices", [])],
        ],
        "trace": [*state.get("trace", []), {"node": "cells", "missing": missing, "log": log}],
    }
