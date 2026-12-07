import asyncio
import json
import sys

sys.path.insert(0, ".")
from app.agent import integrated

QS = sys.argv[1:]


async def main():
    for q in QS:
        out = await integrated.handle(None, q)
        print("=" * 70)
        print("Q:", q, "| status:", out["status"])
        print("basis:", json.dumps(out["trace"]["basis"], ensure_ascii=False))
        print(
            "asked:",
            [
                o.get("input")
                for o in out["trace"]["agent_tools"]
                if o.get("tool") == "query_statistics"
            ],
        )
        et = out["trace"]["engine_trace"]
        for k, v in et.items():
            errs = [t for t in v if t.get("errors")]
            if errs:
                print("plan errors", k, json.dumps(errs, ensure_ascii=False)[:600])
        print(out["answer"])


asyncio.run(main())
