"""규칙 통과한 Sonnet 문장을 실제 nli_gate.score 로 판정 (템플릿과 다른 것만)"""

import json
import sys
import time

from app.services.qa import nli_gate

recs = json.load(open(sys.argv[1], encoding="utf-8"))
t = time.time()
for r in recs:
    if r.get("used2") and r["text2"].strip() != r["template"].strip():
        s, sent = nli_gate.score(r["template"], r["text2"])
        r["nli"], r["nli_sent"] = round(s, 4), sent
json.dump(recs, open(sys.argv[2], "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("done", round(time.time() - t, 1), "s")
