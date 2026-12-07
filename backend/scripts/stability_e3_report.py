"""E3(같은 뜻 · 다른 말) 분석: 원문과 변형을 1번씩 돌려 단계별로 같은지 비교.

python scripts/stability_e3_report.py <e3.jsonl> <stability_paraphrase_1206.csv> <e1.jsonl>
기준선: E1 에서 같은 질문 1번째 · 2번째 실행이 갈린 비율 (반복만으로 생기는 차이).
"""

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stability_report as sr  # noqa: E402

STAGES = sr.STAGES


def differ(a: dict, b: dict) -> dict:
    return {s: sr.canon(a[s]) != sr.canon(b[s]) for s in STAGES}


def main() -> None:
    e3 = [json.loads(x) for x in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines() if x]
    rows = {r["id"]: r for r in csv.DictReader(Path(sys.argv[2]).open(encoding="utf-8-sig"))}
    e1 = [json.loads(x) for x in Path(sys.argv[3]).read_text(encoding="utf-8").splitlines() if x]

    # 기준선: E1 같은 질문 1번째 vs 2번째
    runs = defaultdict(dict)
    for r in e1:
        runs[r["id"]][r["run"]] = r
    base = {s: 0 for s in STAGES}
    nb = 0
    for v in runs.values():
        if 1 in v and 2 in v:
            nb += 1
            d = differ(sr.fingerprint(v[1]), sr.fingerprint(v[2]))
            for s in STAGES:
                base[s] += d[s]

    got = {r["id"]: r for r in e3 if r.get("status") != "error"}
    pairs = defaultdict(dict)
    for rid, r in got.items():
        row = rows[rid]
        pairs[row["pair"]][row["kind"]] = r
    cnt = {s: 0 for s in STAGES}
    first = defaultdict(int)
    lines = []
    n = 0
    for pid, p in sorted(pairs.items()):
        if "원문" not in p or "변형" not in p:
            continue
        n += 1
        a, b = p["원문"], p["변형"]
        d = differ(sr.fingerprint(a), sr.fingerprint(b))
        for s in STAGES:
            cnt[s] += d[s]
        f = next((s for s in STAGES if d[s]), "-")
        first[f] += 1
        ok = lambda r: {True: "O", False: "X", None: "?"}[sr.correct(r, rows[r["id"]])]  # noqa: E731
        row = rows[a["id"]]
        lines.append(
            f"| {pid} | {row['group']} · {row['expect']} | {ok(a)}{ok(b)} | "
            + " | ".join("≠" if d[s] else "·" for s in STAGES)
            + f" | {sr.KO.get(f, f)} |\n|  | 원문: {a['question']} / 변형: {b['question']} |"
            + " |" * (len(STAGES) + 2)
        )
    print(f"# E3 같은 뜻 · 다른 말 — {n}쌍, 각 1번\n")
    print("## 원문 vs 변형이 갈린 쌍 (기준선: E1 같은 질문 두 번이 갈린 비율)")
    print("| 단계 | 원문 vs 변형 갈림 | 처음 갈린 곳 | 기준선(반복만) |")
    print("|---|---|---|---|")
    for s in STAGES:
        print(
            f"| {sr.KO[s]} | {cnt[s]}/{n} ({cnt[s] / max(n, 1):.0%}) | {first[s]} | "
            f"{base[s]}/{nb} ({base[s] / max(nb, 1):.0%}) |"
        )
    print(f"| (모두 같음) | | {first['-']} | |\n")
    print("## 쌍별 (≠ 갈림, · 같음 / 정답: 원문·변형)")
    print("| 쌍 | 종류 | 정답 | " + " | ".join(sr.KO[s] for s in STAGES) + " | 처음 갈린 곳 |")
    print("|---|---|---|" + "---|" * len(STAGES) + "---|")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
