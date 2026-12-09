import asyncio
from dataclasses import replace
from datetime import date
from typing import Any

from app.askflow.exec import units
from app.askflow.exec.fetch import FetchError, fetch
from app.askflow.exec.frame import Frame
from app.askflow.exec.run import EXACT_KINDS, run_steps
from app.askflow.nodes.plan import offer_projection
from app.askflow.state import AskState

MAX_CELLS = 300


def _merge(frames: list[Frame]) -> Frame:
    out = frames[0]
    for f in frames[1:]:
        out = out.derive(
            {**out.cells, **f.cells}, digits=out.digits, roles={**out.roles, **f.roles}
        )
        out.missing = [*out.missing, *f.missing]
        out.source = [*out.source, *f.source]
    return out


async def read_value(
    cell: dict, value: dict, today: date
) -> tuple[Frame | None, list[str], str | None]:
    """값 하나: 시점 꼴이 여러 개(예: 2015년과 최신)면 각각 읽어 합친다.

    셋째 값: 사용자가 해 · 달을 직접 정한 시점이 표에 없어 가까운 시점으로 바꿔 읽었으면 그
    설명. 이 값으로 다른 값과 비교 · 계산하지 않는다 (run_steps 의 moved).
    """
    periods = value.get("period")
    periods = periods if isinstance(periods, list) else [periods or {"kind": "latest"}]
    frames, changed, moved = [], [], []
    for p in periods:
        try:
            got = await asyncio.to_thread(fetch, replace(cell["spec"], period=p), today)
        except FetchError as e:
            return None, [f"{value['id']}: 칸 지정 오류 — {e}"], None
        frames.append(got.frame)
        if got.resolved.changed:
            changed.append(f"{value['id']}: {got.resolved.changed}")
            if isinstance(p, dict) and p.get("kind") in EXACT_KINDS:
                moved.append(got.resolved.changed)
    return _merge(frames), changed, "; ".join(moved) or None


ORDERED = {
    "top_n": True,
    "top_pct": True,
    "argmax": True,
    "bottom_n": False,
    "argmin": False,
    "rank": False,
}


def show(frame: Frame, user_digits: int | None, desc: bool | None = None) -> list[dict[str, Any]]:
    items = sorted(frame.cells.items())
    if desc is None and len({k.period for k, _ in items}) == 1 and len(items) > 1:
        desc = True
    if desc is not None:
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
    """시점 하나짜리 값들(최신 등)끼리 시점이 다르면 밝힌다 (결정 B6) — 계산은 하되 답에 적는다."""
    periods = {vid: {k.period for k in f.cells} for vid, f in values.items()}
    single = {vid: next(iter(ps)) for vid, ps in periods.items() if len(ps) == 1}
    if len(set(single.values())) > 1:
        return ["값마다 시점이 다름: " + " · ".join(f"{v} {p}" for v, p in single.items())]
    return []


STEP_CELLS = 400


def _moved_results(moved: dict[str, str], log: list[dict]) -> dict[str, str]:
    """시점이 바뀐 값과 그 값에서 나온 단계 결과 id → 설명 (이름표에 실제 시점을 밝히려고).

    계획의 이름표는 물은 시점('1995년 …')으로 적혀 있어 바뀐 값을 그대로 두면 물은 시점의 값처럼
    보인다 (T-073). 이름표 뒤에 '물은 시점 아님 — 그 해(1995) 자료가 없어 가장 가까운 2000 값'을
    붙인다.
    """
    out = dict(moved)
    for entry in log:
        why = [out[i] for i in entry.get("in") or [] if i in out]
        if why:
            out[entry["id"]] = " · ".join(dict.fromkeys(why))
    return out


def _dropped(env: dict[str, Frame], entry: dict, out: Frame) -> list[str]:
    """입력 하나인 연산에서 입력에는 있는데 결과에 없는 칸 이름.

    순위 · 거르기가 뺀 전국 · 동부 등이다. 읽었지만 계산에 안 쓴 칸이 화면에 보이게 하려고 코드가 두
    칸 목록을 비교만 한다.
    """
    ins = entry.get("in") or []
    if len(ins) != 1 or (src := env.get(ins[0])) is None or not src.cells:
        return []
    kept = {(k.region, k.label) for k in out.cells}
    if not kept or not kept <= {(k.region, k.label) for k in src.cells}:
        return []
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
    moved: dict[str, str] = {}
    reads = await asyncio.gather(*(read_value(c, by_id[v], today) for v, c in found.items()))
    for (vid, cell), (frame, ch, mv) in zip(found.items(), reads, strict=True):
        if cell.get("changed"):
            changed.append(f"{vid}: {cell['changed']}")
        changed += ch if frame is not None else []
        if frame is None:
            missing += ch
            continue
        values[vid] = frame
        if mv:
            moved[vid] = mv
    changed += _period_mismatch(values)
    env, log = run_steps(values, plan.get("steps") or [], today, moved)
    moved_out = _moved_results(moved, log)
    digits = (plan.get("output") or {}).get("user_digits")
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
        label = item.get("label")
        if why := moved_out.get(item["from"]):
            label = f"{label or item['from']} (물은 시점 아님 — {why})"
        shown.append(
            {
                "from": item["from"],
                "label": label,
                "kind": f.kind,
                "unit": f.unit,
                "cells": show(f, digits, _order(step_of.get(item.get("from")))),
                "missing": f.missing[-5:],
                **({"meta": f.meta} if f.meta else {}),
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
