"""저장된 통합판 실행 몇 줄을 한 대화로 보고 인사이트 보고서 쓰기.

python scripts/insight_report_try.py 파일 줄번호,줄번호 ["원하는 보고서"] ["고칠 말"]
"""

import asyncio
import json
import sys

from app.services import insight_report
from app.services.ask import ask_session


async def main() -> None:
    path, lines = sys.argv[1], {int(x) for x in sys.argv[2].split(",")}
    request = sys.argv[3] if len(sys.argv) > 3 else None
    revise = sys.argv[4] if len(sys.argv) > 4 else None
    lookups, questions = [], []
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        if n in lines:
            d = json.loads(line)
            questions.append(d["question"])
            lookups += [o for o in d["trace"]["agent_tools"] if o.get("tool") == "query_statistics"]
    c = await insight_report.write(lookups, questions, request)
    print(c["generated_by"], "| 후보", c["candidates_total"], "| warnings:", c["warnings"])
    print(ask_session._insight_report_text(c))  # noqa: SLF001
    if revise:
        again = " / ".join(x for x in (request, revise) if x)
        c = await insight_report.write(lookups, questions, again, c)
        print(f"\n=== 고치기: {revise} |", c["generated_by"], c["warnings"])
        print(ask_session._insight_report_text(c))  # noqa: SLF001


asyncio.run(main())
