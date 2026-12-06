"""통합판 화면 응답 확인: python scripts/integ_screen_one.py "질문" ["이어 묻기"...]
/ask 와 같은 모양(AskResponse)으로 통과하는지와 화면에 쓰는 칸을 찍는다."""

import asyncio
import json
import sys

from app.agent import integrated_screen
from app.schemas.ask import AskResponse


async def main() -> None:
    sid = None
    for q in sys.argv[1:]:
        res = await integrated_screen.handle(sid, q, None)
        sid = res["session_id"]
        AskResponse(**res)
        tables = res.get("tables") or {}
        print(f"\n### {q}\nstatus={res['status']} request_type={res['request_type']}")
        print(res["answer"])
        print("applied:", json.dumps(res["applied"], ensure_ascii=False))
        print("sources:", [s["name"] for s in res["sources"]])
        print(
            "cards:",
            [c["tbl_nm"] for c in tables.get("recommendations") or []],
            "related:",
            len(tables.get("related") or []),
        )
        print("clarification:", res.get("clarification"))
        print("chart:", bool(res.get("chart")), "charts:", len(res.get("charts") or []))


asyncio.run(main())
