"""대화 능력 평가셋을 기존 경로(workflow)와 대화 계층(agent)으로 나란히 돌려 표를 만든다.

    python -m scripts.eval_conversation --golden eval/conversation_v0.1_1205.csv

자동 채점은 하지 않는다 (일상 · 개념 · 복합 질문은 기대 행동이 글이라서).
턴마다 두 답 · 시간 · LLM 호출 수 · agent 가 부른 도구를 남긴다.
"""

import argparse
import asyncio
import csv
import json
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from scripts import eval_devset as ev

OUT_DIR = Path("data/eval")


def _cell(text: str, limit: int = 600) -> str:
    text = (text or "").strip().replace("|", "\\|").replace("\n", "<br>")
    return text[:limit] + ("…" if len(text) > limit else "")


def _head(r: dict) -> str:
    return f"[{r['status']} · {r['ms'] / 1000:.1f}s · LLM {r['llm']}]"


async def _run(engine: str, turns: list[dict[str, str]]) -> list[dict]:
    ev.ENGINE = engine
    sid, out = None, []
    for row in turns:
        start = time.perf_counter()
        res = await ev._turn(sid, row["질문"])
        sid = res.get("session_id") or sid
        trace = res.get("trace") or {}
        out.append(
            {
                "answer": res.get("answer") or res.get("error") or "",
                "status": res.get("status"),
                "ms": round((time.perf_counter() - start) * 1000),
                "llm": trace.get("llm_calls_total") or len(trace.get("llm_calls") or []),
                "tools": [
                    f"{t.get('tool')}({t.get('input')}) → {t.get('status', '')}"
                    for t in trace.get("agent_tools") or []
                ],
            }
        )
    return out


async def main(path: Path) -> None:
    from app.core.config import get_settings

    get_settings().question_cache = False
    ev._memory_sessions()
    with path.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    convs: dict[str, list[dict[str, str]]] = defaultdict(list)
    for r in rows:
        convs[r["대화 ID"]].append(r)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    stem = OUT_DIR / f"conversation_{datetime.now():%Y%m%d_%H%M%S}"
    lines = [
        f"# 대화 능력 비교 ({path.name})",
        "",
        "| 대화 | 턴 | 구분 | 유형 | 질문 | 기대 행동 | workflow | agent | agent 도구 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    raw = []
    for cid, turns in convs.items():
        turns.sort(key=lambda r: int(r["턴"]))
        wf = await _run("workflow", turns)
        ag = await _run("agent", turns)
        for row, w, a in zip(turns, wf, ag, strict=True):
            raw.append({"row": row, "workflow": w, "agent": a})
            lines.append(
                f"| {cid} | {row['턴']} | {row['구분']} | {row['유형']} | {_cell(row['질문'])} "
                f"| {_cell(row['기대 행동'])} "
                f"| {_head(w)}<br>{_cell(w['answer'])} "
                f"| {_head(a)}<br>{_cell(a['answer'])} "
                f"| {_cell('<br>'.join(a['tools']), 400)} |"
            )
        print(f"{cid} 끝", flush=True)
    stem.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    stem.with_suffix(".raw.json").write_text(
        json.dumps(raw, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    print(f"저장: {stem}.md")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--golden", type=Path, required=True)
    asyncio.run(main(parser.parse_args().golden))
