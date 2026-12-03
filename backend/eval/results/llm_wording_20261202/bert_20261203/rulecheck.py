import json
import sys

from app.services.qa import llm_wording as lw

rows = json.load(open(sys.argv[1], encoding="utf-8"))
for r in rows:
    if r["src"] != "syn":
        continue
    _, slots = lw.mask(r["p"])
    d = lw.dedupe_units(lw.remask(r["h"], slots), slots)
    why = lw.check(d, r["p"], slots, {})
    r["rule_ok"], r["why"] = why is None, why
json.dump(rows, open(sys.argv[1], "w", encoding="utf-8"), ensure_ascii=False, indent=0)
print(
    {
        k: sum(1 for r in rows if r["src"] == "syn" and r.get("kind") == k and r["rule_ok"])
        for k in ("cond", "swap", "dir", "cmp", "cause")
    }
)
for r in rows:
    if r["src"] == "syn" and not r["rule_ok"]:
        print(r["kind"], r["why"])
