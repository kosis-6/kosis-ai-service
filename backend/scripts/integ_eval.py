"""통합 대화 계층 복합 질문 실험 (exp/integrated-1206).

python scripts/integ_eval.py <이름표> <out.jsonl> [동시 실행 수]
이미 있는 id 는 건너뛴다(이어 돌리기). INTEG_IDS=V2-032,P-01 처럼 일부만 돌릴 수 있다.
12/06 나누기 · 통째로 비교 실험 결과: eval/results/integrated_1206/ (통째로 코드는 뺐음).
"""

import asyncio
import csv
import json
import os
import sys
import time
from pathlib import Path

MODE, OUT = sys.argv[1], Path(sys.argv[2])
CONC = int(sys.argv[3]) if len(sys.argv) > 3 else 3

from app.agent import integrated  # noqa: E402

SET = Path(__file__).resolve().parents[1] / "eval" / "integrated_compound_1206.csv"


async def one(row: dict, gate: asyncio.Semaphore, lock: asyncio.Lock) -> None:
    async with gate:
        t = time.perf_counter()
        try:
            res = await asyncio.wait_for(integrated.handle(None, row["question"]), 900)
            rec = {
                **row,
                "mode": MODE,
                "status": res["status"],
                "answer": res["answer"],
                "trace": res["trace"],
            }
        except Exception as e:  # 한 문항 실패가 전체를 멈추지 않게
            rec = {**row, "mode": MODE, "status": "error", "answer": "", "error": repr(e)[:300]}
        rec["sec"] = round(time.perf_counter() - t, 1)
        async with lock:
            with OUT.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        print(f"[{MODE}] {row['id']} {rec['status']} {rec['sec']}s", flush=True)


async def main() -> None:
    rows = list(csv.DictReader(SET.open(encoding="utf-8-sig")))
    only = [x for x in os.environ.get("INTEG_IDS", "").split(",") if x]
    if only:  # 일부 문항만 (예: INTEG_IDS=V2-032,P-01)
        rows = [r for r in rows if r["id"] in only]
    done = set()
    if OUT.exists():
        done = {json.loads(line)["id"] for line in OUT.open(encoding="utf-8") if line.strip()}
    gate, lock = asyncio.Semaphore(CONC), asyncio.Lock()
    await asyncio.gather(*(one(r, gate, lock) for r in rows if r["id"] not in done))


asyncio.run(main())
