"""통합판 화면 경로로 질문 몇 개 → 답의 report_data 로 인사이트 보고서 (DB 보고서 행은 만들지 않음)

python scripts/insight_e2e.py "질문1" "질문2" … [--topic "주제"]
"""

import asyncio
import json
import sys

from app.agent import integrated_screen
from app.services import reports


async def main() -> None:
    args = sys.argv[1:]
    topic = None
    if "--topic" in args:
        i = args.index("--topic")
        topic, args = args[i + 1], args[:i] + args[i + 2 :]
    sid, items = None, []
    for q in args:
        res = await integrated_screen.handle(sid, q, None)
        sid = res["session_id"]
        print(f"Q: {q}\n  status={res['status']} reportable={res['reportable']}")
        if res.get("report_data"):
            items.append({"snapshot": {"question": q, "report_data": res["report_data"]}})
    content = await reports._insight_content({"purpose": topic, "items": items})  # noqa: SLF001
    print(json.dumps({k: content[k] for k in ("topic", "topic_from", "topic_kind", "intro",
                                               "insights", "wrapup", "generated_by", "warnings")},
                     ensure_ascii=False, indent=1))  # fmt: skip


asyncio.run(main())
