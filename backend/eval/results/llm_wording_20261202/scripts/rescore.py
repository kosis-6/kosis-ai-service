"""벤치 결과를 LLM 을 다시 부르지 않고 지금 검증 코드로 다시 채점한다."""

import collections
import json
import re
import sys

from app.services.llm import llm_json
from app.services.qa import llm_wording as lw

REGION = re.compile(r"[가-힣]+(?:특별시|광역시|특별자치시|특별자치도|도|시|군|구)(?![가-힣])")
NOT_REGION = {"시도", "시군구", "인구", "가구", "지구", "연구", "추계가구", "전국"}


def region_lost(template, filled):
    names = {m for m in REGION.findall(template) if m not in NOT_REGION and not m.endswith("인구")}
    return sorted(r for r in names if r not in filled)


out = {}
for path in sys.argv[1:]:
    recs = json.load(open(path, encoding="utf-8"))
    for r in recs:
        raw = r.get("raw") or ""
        if not raw or raw.startswith("ERR") or raw == "refusal":
            r["why2"] = r.get("why") or "응답 없음"
            r["used2"] = False
            continue
        parsed = llm_json.loads(raw)[0]
        draft = (parsed or {}).get("text")
        if not draft and r.get("model") == "dash":
            draft = re.sub(r"^\s*(답 문장|고쳐 쓴 답 문장)\s*:\s*", "", raw.strip())
        if not draft:
            r["why2"], r["used2"] = "JSON 아님", False
            continue
        masked, slots = lw.mask(r["template"])
        d = lw.dedupe_units(lw.remask(draft, slots), slots)
        why = lw.check(d, r["template"], slots, {})
        filled = lw.fill(d, slots).strip()
        if not why and (lost := region_lost(r["template"], filled)):
            why = f"빠진 지역 {lost}"
        r["why2"], r["used2"], r["text2"] = why, why is None, filled
    json.dump(recs, open(path.replace(".json", "_rescored.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1)  # fmt: skip
    c = collections.Counter(
        "통과" if r["used2"] else re.split(r" \[| \{|:", r["why2"] or "")[0] for r in recs
    )
    ms = sorted(r["ms"] for r in recs if r.get("ms"))
    print(f"== {path}  n={len(recs)}  ms 중앙 {ms[len(ms) // 2]} p90 {ms[int(len(ms) * 0.9)]}")
    for k, v in c.most_common():
        print(f"  {v:3d} {k}")
