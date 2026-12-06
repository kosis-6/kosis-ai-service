"""저장된 통합판 실행 몇 줄을 한 대화로 보고 인사이트 보고서 쓰기.

python scripts/insight_report_try.py 파일 줄번호,줄번호 ["주제"]
"""

import asyncio
import json
import sys

from app.services import insight_report


async def main() -> None:
    path, lines = sys.argv[1], {int(x) for x in sys.argv[2].split(",")}
    topic = sys.argv[3] if len(sys.argv) > 3 else None
    lookups, questions = [], []
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        if n in lines:
            d = json.loads(line)
            questions.append(d["question"])
            lookups += [o for o in d["trace"]["agent_tools"] if o.get("tool") == "query_statistics"]
    c = await insight_report.write(lookups, questions, topic)
    print("주제:", c["topic"], f"({c['topic_from']}, {c['topic_kind']})", "|", c["generated_by"])
    print("들어가며:", c["intro"])
    for i in c["insights"]:
        print(f"- [{i['id']} {i['kind']}] {i['statement']}\n    왜: {i['why']}")
    w = c["wrapup"]
    for key in ("summary", "supports", "against"):
        for x in w[key]:
            print(f"  {key}: {x['text']} {x['refs']}")
    print("  missing:", w["missing"])
    print("후보 전체:", c["candidates_total"], "| warnings:", c["warnings"])


asyncio.run(main())
