"""E2(엔진만 반복) 중간 분석: 같은 문장을 엔진에 넣었을 때 갈리는지 + 같은 횟수로 자른 E1 과 비교.

python scripts/stability_e2_report.py <e1.jsonl> <e2.jsonl>
"""

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stability_report as sr  # noqa: E402

ENG = ["table", "plan", "cells", "facts"]


def eng_fp(engine: list) -> dict:
    fp = sr.fingerprint({"engine": engine, "tools": [], "route": {}, "answer": "", "status": ""})
    return {k: fp[k] for k in ENG}


def call_fp(e: dict) -> dict:
    return eng_fp([e])


def main() -> None:
    e1 = [json.loads(x) for x in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines() if x]
    e2 = [json.loads(x) for x in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines() if x]
    e2 = [r for r in e2 if r.get("status") != "error"]
    by2 = defaultdict(list)
    for r in e2:
        by2[r["id"]].append(r)
    by1 = defaultdict(list)
    for r in e1:
        by1[r["id"]].append(r)

    div1, div2, first1, first2 = Counter(), Counter(), Counter(), Counter()
    rows = []
    for qid in sorted(by2):
        runs2 = sorted(by2[qid], key=lambda r: r["run"])
        k = len(runs2)
        if k < 2:
            continue
        runs1 = sorted(by1[qid], key=lambda r: r["run"])[:k]
        f2 = [eng_fp(r["engine"]) for r in runs2]
        f1 = [eng_fp(r.get("engine") or []) for r in runs1]
        d2 = {s: len({sr.canon(f[s]) for f in f2}) for s in ENG}
        d1 = {s: len({sr.canon(f[s]) for f in f1}) for s in ENG}
        for s in ENG:
            div1[s] += d1[s] > 1
            div2[s] += d2[s] > 1
        a = next((s for s in ENG if d1[s] > 1), "-")
        b = next((s for s in ENG if d2[s] > 1), "-")
        first1[a] += 1
        first2[b] += 1
        cell = lambda d: " ".join(str(d[s]) if d[s] > 1 else "·" for s in ENG)  # noqa: E731
        rows.append(f"| {qid} | {k} | {cell(d1)} | {cell(d2)} |")

    # 엔진 호출 단위: 같은 입력 문장끼리
    by_input = defaultdict(list)
    for r in e2:
        for e in r["engine"]:
            by_input[(r["id"], e["input"])].append(call_fp(e))
    calls = {k: v for k, v in by_input.items() if len(v) >= 2}
    call_div = Counter()
    call_first = Counter()
    for v in calls.values():
        d = {s: len({sr.canon(f[s]) for f in v}) for s in ENG}
        for s in ENG:
            call_div[s] += d[s] > 1
        call_first[next((s for s in ENG if d[s] > 1), "-")] += 1

    n = len(rows)
    print(f"# E2 중간 — {n}문항 (문항당 2~3번), 저장된 실행 {len(e2)}번\n")
    print("## 문항 단위: 같은 횟수로 자른 E1 vs E2 (갈린 문항 수)")
    print("| 단계 | E1 (대화 계층 포함) 갈림 | E1 처음 갈림 | E2 (문장 고정) 갈림 | E2 처음 갈림 |")
    print("|---|---|---|---|---|")
    for s in ENG:
        print(f"| {sr.KO[s]} | {div1[s]} | {first1[s]} | {div2[s]} | {first2[s]} |")
    print(f"| (엔진 단계 모두 같음) | | {first1['-']} | | {first2['-']} |\n")
    print(f"## 엔진 호출 단위 (같은 문장 {len(calls)}개, 각 2~3번)")
    print("| 단계 | 갈린 문장 | 처음 갈린 단계 |")
    print("|---|---|---|")
    for s in ENG:
        print(f"| {sr.KO[s]} | {call_div[s]} | {call_first[s]} |")
    print(f"| (모두 같음) | | {call_first['-']} |\n")
    print("## 문항별 (표 · 계획 · 칸 · 결과 순, 숫자 = 갈린 가지 수)")
    print("| id | 횟수 | E1 | E2 |")
    print("|---|---|---|---|")
    print("\n".join(rows))


if __name__ == "__main__":
    main()
