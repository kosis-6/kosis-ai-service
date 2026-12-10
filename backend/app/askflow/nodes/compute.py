"""계산 노드: 칸 고르기 결과로 값을 읽고(fetch) 계획의 연산을 실행해 사실 목록(facts)을 만든다.

LLM을 부르지 않는다. 결정 G1: facts = 값 · 단위 · 시점 · 지역 · 출처 · 계산식 · 바꾼 조건 · 빠진 것.
답 쓰기 · 판정 노드는 facts 만 보고 일한다 (숫자는 여기서만 만든다).
"""

import asyncio
from dataclasses import replace
from datetime import date
from typing import Any

from app.askflow.exec import units
from app.askflow.exec.fetch import FetchError, fetch
from app.askflow.exec.frame import Frame
from app.askflow.exec.run import run_steps
from app.askflow.nodes.cells import wants_many
from app.askflow.nodes.plan import offer_projection
from app.askflow.state import AskState

MAX_CELLS = 300  # 한 값에서 사실 목록에 담을 칸 수


def _merge(frames: list[Frame]) -> Frame:
    out = frames[0]
    for f in frames[1:]:
        out = out.derive(
            {**out.cells, **f.cells}, digits=out.digits, roles={**out.roles, **f.roles}
        )
        out.missing = [*out.missing, *f.missing]
        out.source = [*out.source, *f.source]
    return out


async def read_value(cell: dict, value: dict, today: date) -> tuple[Frame | None, list[str]]:
    """값 하나: 시점 꼴이 여러 개(예: 2015년과 최신)면 각각 읽어 합친다"""
    periods = value.get("period")
    periods = periods if isinstance(periods, list) else [periods or {"kind": "latest"}]
    frames, changed = [], []
    for p in periods:
        try:
            got = await asyncio.to_thread(fetch, replace(cell["spec"], period=p), today)
        except FetchError as e:
            return None, [f"{value['id']}: 칸 지정 오류 — {e}"]
        frames.append(got.frame)
        if got.resolved.changed:
            changed.append(f"{value['id']}: {got.resolved.changed}")
    return _merge(frames), changed


ORDERED = {
    "top_n": True,
    "top_pct": True,
    "argmax": True,
    "bottom_n": False,
    "argmin": False,
    "rank": False,
}  # 순위 · 고르기 결과는 값 순서로 보여 준다 (True = 큰 값부터)


def show(frame: Frame, user_digits: int | None, desc: bool | None = None) -> list[dict[str, Any]]:
    items = sorted(frame.cells.items())
    if desc is None and len({k.period for k, _ in items}) == 1 and len(items) > 1:
        # 한 시점의 여러 칸(사유별 · 지역별): 가나다순이면 답 쓰기가 첫 칸을 '가장 많다'로
        # 읽음 (12/05)
        # → 큰 값부터 보여 준다 (보여 주는 순서만, 값은 그대로)
        desc = True
    if desc is not None:  # 순위 결과: 가나다순이 아니라 값 순서 (12/05 점검)
        items.sort(key=lambda kv: (kv[1] is None, -(kv[1] or 0) if desc else (kv[1] or 0)))
    rows = []
    for k, v in items[:MAX_CELLS]:
        rows.append(
            {
                "region": k.region,
                "period": k.period or None,
                "label": k.label or None,
                "value": v,
                "text": frame.text.get(k)
                or units.show(v, frame.kind, frame.unit, frame.digits, user_digits),
            }
        )
    return rows


def _order(step: dict | None) -> bool | None:
    if not step or step.get("op") not in ORDERED:
        return None
    order = (step.get("args") or {}).get("order")
    return ORDERED[step["op"]] if order is None else order != "asc"


def _period_mismatch(values: dict[str, Frame]) -> list[str]:
    """시점 하나짜리 값들(최신 등)끼리 시점이 다르면 밝힌다 (결정 B6) — 계산은 하되 답에 적는다"""
    periods = {vid: {k.period for k in f.cells} for vid, f in values.items()}
    single = {vid: next(iter(ps)) for vid, ps in periods.items() if len(ps) == 1}
    if len(set(single.values())) > 1:
        return ["값마다 시점이 다름: " + " · ".join(f"{v} {p}" for v, p in single.items())]
    return []


STEP_CELLS = 400  # 연산마다 기록할 결과 칸 (화면은 처음 몇 칸 + 더보기)


def _dropped(env: dict[str, Frame], entry: dict, out: Frame) -> list[str]:
    """입력 하나인 연산에서 입력에는 있는데 결과에 없는 칸 이름 (순위 · 거르기가 뺀 전국 · 동부 등).
    코드가 두 칸 목록을 비교만 한다 (12/07 세진: 읽었지만 계산에 안 쓴 칸이 보이게)"""
    ins = entry.get("in") or []
    if len(ins) != 1 or (src := env.get(ins[0])) is None or not src.cells:
        return []
    kept = {(k.region, k.label) for k in out.cells}
    if not kept or not kept <= {(k.region, k.label) for k in src.cells}:
        return []  # 결과 칸이 입력 칸의 일부가 아니면(계산으로 새 칸을 만든 연산) 비교하지 않음
    names = {(k.region, k.label) for k in src.cells} - kept
    return sorted(" · ".join(x for x in n if x) for n in names)


async def compute(state: AskState) -> dict[str, Any]:
    plan = state["plan"]
    found = state["cells"]["found"]
    today = date.today()
    by_id = {v["id"]: v for v in plan.get("values") or [] if isinstance(v, dict) and v.get("id")}
    values: dict[str, Frame] = {}
    changed: list[str] = []
    missing = [f"{vid}: 맞는 표 · 칸을 찾지 못함" for vid in state["cells"]["missing"]]
    # 값마다 DB 읽기는 서로 기다릴 필요가 없어 동시에 (12/07). 합치는 것은 값 순서대로
    reads = await asyncio.gather(*(read_value(c, by_id[v], today) for v, c in found.items()))
    for (vid, cell), (frame, ch) in zip(found.items(), reads, strict=True):
        if cell.get("changed"):
            changed.append(f"{vid}: {cell['changed']}")
        changed += ch if frame is not None else []
        if frame is None:
            missing += ch
            continue
        values[vid] = frame
        # 12/09: 여러 시점을 원했는데 한 시점만 읽힌 값은 표시해 두고, 계산이 다른 시점에 나눠 쓰지
        # 않게
        periods = {k.period for k in frame.cells if k.period}
        if len(periods) == 1 and wants_many(by_id[vid].get("period")):
            frame.short_period = next(iter(periods))
            changed.append(f"{vid}: 여러 해를 원했지만 {frame.short_period} 한 시점만 있음")
    changed += _period_mismatch(values)
    env, log = run_steps(values, plan.get("steps") or [], today)
    digits = (plan.get("output") or {}).get("user_digits")
    # 연산마다 결과 칸 — '이렇게 구했어요'(provenance)가 중간 결과까지 보이게 (12/07)
    for entry in log:
        if (f := env.get(entry["id"])) is not None and f.cells:
            entry["result"] = show(f, digits)[:STEP_CELLS]
            entry["cells_total"] = len(f.cells)
            if dropped := _dropped(env, entry, f):
                entry["dropped"] = dropped
    step_of = {s.get("id"): s for s in plan.get("steps") or [] if isinstance(s, dict)}
    shown = []
    for item in (plan.get("output") or {}).get("show") or []:
        f = env.get(item.get("from"))
        if f is None:
            missing.append(f"{item.get('from')}: 보여 줄 값이 없음")
            continue
        shown.append(
            {
                "from": item["from"],
                "label": item.get("label"),
                "kind": f.kind,
                "unit": f.unit,
                "cells": show(f, digits, _order(step_of.get(item.get("from")))),
                "missing": f.missing[-5:],
                **({"meta": f.meta} if f.meta else {}),  # 검정 · 예측 결과 (12/06 실험)
            }
        )
    facts = {
        "values": {
            vid: {"source": f.source, "unit": f.unit, "kind": f.kind, "cells": show(f, digits)}
            for vid, f in values.items()
        },
        "steps": log,
        "shown": shown,
        "changed": changed,
        "missing": missing,
        "assumptions": plan.get("assumptions") or [],
        "metrics": plan.get("metrics") or [],
    }
    has = any(
        c.get("value") is not None or (c.get("text") and c.get("text") != "못 냄")
        for s in shown
        for c in s.get("cells") or []
    )
    # 실제 값 표를 끝까지 못 찾았고 앞에서 추계 표를 막았으면 추계로 볼지 되묻는다 (12/07 세진)
    offer = offer_projection(state, has)
    return {
        "facts": facts,
        **offer,
        "trace": [
            *state.get("trace", []),
            {
                "node": "compute",
                "shown": len(shown),
                "missing": missing[:10],
                **({"offer_projection": offer["plan"]["clarify"]["table"]} if offer else {}),
            },
        ],
    }
