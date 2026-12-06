"""저장된 통합판 실행(jsonl)의 조회 결과로 인사이트 후보 보기

python scripts/insight_from_runs.py 파일 [줄 번호…]
"""

import json
import sys

from app.services import insights

path, picks = sys.argv[1], [int(x) for x in sys.argv[2:]]
for n, line in enumerate(open(path, encoding="utf-8"), 1):
    if picks and n not in picks:
        continue
    d = json.loads(line)
    lookups = [o for o in d["trace"]["agent_tools"] if o.get("tool") == "query_statistics"]
    cands = insights.candidates(insights.facts_of(lookups))
    print(f"== {n} {d['question']}  (후보 {len(cands)})")
    for c in cands[:6]:
        print("  ", c["id"], c["kind"], "|", c["statement"])
