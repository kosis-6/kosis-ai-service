"""답 흔들림 실험 (exp/integrated-1206, 12/06): 같은 질문을 반복해 단계별 차이를 기록한다.

python scripts/stability_run.py e1 <질문셋.csv> <out.jsonl> [반복 수] [동시 실행 수] [id,id,...]
python scripts/stability_run.py e2 <e1결과.jsonl> <out.jsonl> [반복 수] [동시 실행 수]

- e1: 통합판 전체(integrated.handle)를 문항마다 반복.
  엔진 호출마다 검색 · 표 · 계획 · 칸 · facts를 함께 저장.
- e2: e1 첫 실행에서 조회 담당이 넘긴 문장을 엔진에서만 반복.
질문셋 CSV는 id · question 열 또는 문항 ID · 질문 열을 사용한다.
이미 있는 (id, run) 은 건너뛴다 (이어 돌리기). 제품 코드는 고치지 않고 engine.lookup 만 감싼다.
"""

import asyncio
import contextvars
import csv
import json
import sys
import time
from pathlib import Path

from app.agent import integrated
from app.askflow import engine

CAPTURE: contextvars.ContextVar[list | None] = contextvars.ContextVar("capture", default=None)
_lookup = engine.lookup


def snapshot(question: str, st: dict) -> dict:
    """엔진 상태에서 단계별 지문에 필요한 것만"""
    search = st.get("search") or {}
    pick = st.get("pick") or {}
    plan = st.get("plan") or {}
    cells = st.get("cells") or {}
    facts = st.get("facts") or {}
    return {
        "input": question,
        "status": engine.status_of(st),
        "search": {
            "rewrite": next(
                (t.get("rewrite") for t in st.get("trace") or [] if t.get("node") == "search"),
                None,
            ),
            "top": [c.get("tbl_id") for c in (search.get("candidates") or [])],
        },
        "pick": {"tbl_id": pick.get("tbl_id"), "fallback": pick.get("fallback")},
        "plan": plan,
        "plan_errors": st.get("plan_errors"),
        "cells": {
            vid: {k: f.get(k) for k in ("table", "spec", "changed")}
            for vid, f in (cells.get("found") or {}).items()
            if isinstance(f, dict)
        },
        "cells_missing": cells.get("missing"),
        "facts": {k: facts.get(k) for k in ("shown", "values", "changed", "missing")},
        "models": [
            {"node": t.get("node"), "model": t.get("model")}
            for t in st.get("trace") or []
            if t.get("model")
        ],
    }


async def wrapped_lookup(question: str, *args, **kwargs):
    st = await _lookup(question, *args, **kwargs)
    box = CAPTURE.get()
    if box is not None:
        box.append(snapshot(question, st))
    return st


engine.lookup = wrapped_lookup


def load_set(path: Path, only: set[str] | None) -> list[dict]:
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    out = []
    for r in rows:
        rid = r.get("id") or r.get("문항 ID")
        q = r.get("question") or r.get("질문")
        if not rid or not q or (only and rid not in only):
            continue
        out.append({"id": rid, "question": q, "row": r})
    return out


def done_keys(out: Path) -> set[tuple[str, int]]:
    if not out.exists():
        return set()
    keys = set()
    for line in out.open(encoding="utf-8"):
        if line.strip():
            r = json.loads(line)
            keys.add((r["id"], r["run"]))
    return keys


async def write(out: Path, lock: asyncio.Lock, rec: dict) -> None:
    async with lock:
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")


async def e1_one(item: dict, run: int, out: Path, gate, lock) -> None:
    async with gate:
        box: list = []
        CAPTURE.set(box)
        t = time.perf_counter()
        rec = {"exp": "e1", "id": item["id"], "run": run, "question": item["question"]}
        try:
            res = await asyncio.wait_for(integrated.handle(None, item["question"]), 900)
            tr = res.get("trace") or {}
            rec |= {
                "status": res.get("status"),
                "route": tr.get("route"),
                "agent": tr.get("agent"),
                "tools": [
                    {k: v for k, v in o.items() if k not in ("results",)}
                    | (
                        {
                            "results": [
                                {
                                    "label": r.get("label"),
                                    "unit": r.get("unit"),
                                    "cells": [c.get("text") for c in r.get("cells") or []],
                                }
                                for r in o.get("results") or []
                            ]
                        }
                        if o.get("results")
                        else {}
                    )
                    for o in tr.get("agent_tools") or []
                ],
                "writer": tr.get("writer"),
                "engine": box,
                "answer": res.get("answer"),
            }
        except Exception as e:  # 한 실행 실패가 전체를 멈추지 않게
            rec |= {"status": "error", "error": repr(e)[:300], "engine": box}
        rec["sec"] = round(time.perf_counter() - t, 1)
        await write(out, lock, rec)
        print(f"[e1] {item['id']} #{run} {rec['status']} {rec['sec']}s", flush=True)


async def e2_one(item: dict, run: int, out: Path, gate, lock) -> None:
    async with gate:
        box: list = []
        CAPTURE.set(box)
        t = time.perf_counter()
        rec = {"exp": "e2", "id": item["id"], "run": run, "question": item["question"]}
        try:
            for q in item["inputs"]:  # 첫 실행에서 넘긴 문장들 (순서대로)
                await asyncio.wait_for(engine.lookup(q), 900)
            rec["status"] = "done"
        except Exception as e:
            rec |= {"status": "error", "error": repr(e)[:300]}
        rec["engine"] = box
        rec["sec"] = round(time.perf_counter() - t, 1)
        await write(out, lock, rec)
        print(f"[e2] {item['id']} #{run} {rec['status']} {rec['sec']}s", flush=True)


async def main() -> None:
    exp, src, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    reps = int(sys.argv[4]) if len(sys.argv) > 4 else 5
    conc = int(sys.argv[5]) if len(sys.argv) > 5 else 3
    only = set(sys.argv[6].split(",")) if len(sys.argv) > 6 and sys.argv[6] else None
    done = done_keys(out)
    gate, lock = asyncio.Semaphore(conc), asyncio.Lock()
    if exp == "e1":
        items = load_set(src, only)
        fn = e1_one
    else:
        first = {}
        for line in src.open(encoding="utf-8"):
            r = json.loads(line)
            if r.get("run") == 1 and r.get("engine"):
                first[r["id"]] = {
                    "id": r["id"],
                    "question": r["question"],
                    "inputs": [e["input"] for e in r["engine"]],
                }
        items = [first[k] for k in sorted(first)]
        fn = e2_one
    jobs = [(it, k) for k in range(1, reps + 1) for it in items if (it["id"], k) not in done]
    await asyncio.gather(*(fn(it, k, out, gate, lock) for it, k in jobs))


asyncio.run(main())
