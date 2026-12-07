"""통합 대화 계층 실행 (exp/integrated-1206).

python scripts/integ_one.py "질문" ["이어 묻기" ...]
"""

import asyncio
import json
import sys

from app.agent import integrated


async def main() -> None:
    qs = sys.argv[1:]
    sid = None
    for q in qs:
        res = await integrated.handle(sid, q)
        sid = res["session_id"]
        print("=" * 80, "\nQ:", q, "| status:", res["status"], "| ms:", res["trace"]["agent_ms"])
        for s in res["trace"]["agent"]:
            print("  step", json.dumps(s, ensure_ascii=False)[:400])
        for o in res["trace"]["agent_tools"]:
            print("  tool", json.dumps(o, ensure_ascii=False)[:700])
        print("A:", res["answer"])


asyncio.run(main())
