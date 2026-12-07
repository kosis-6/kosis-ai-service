"""통합 실험 채점 (exp/integrated-1206): 정답 수치가 답에 있는지 + 행동(답 · 되묻기 · 거절).

python scripts/integ_grade.py eval/results/integ_split.jsonl eval/results/integ_whole.jsonl
숫자 대조는 devset_grade 의 numbers · same_number (반올림 허용).
"""

import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from devset_grade import numbers, same_number  # noqa: E402

MAX_GOLD = 6


def gold_numbers(gold: str):
    head = re.split(r"\s허용\s*:", gold)[0]
    return [n for n in numbers(head) if not n.date][:MAX_GOLD]


def found(n, got) -> bool:
    return any(same_number(n, g) for g in got if not g.date)


def asked(answer: str) -> bool:
    return bool(re.search(r"\?|어느|어떤 지역|알려 주시|말씀해|중 어디|선택", answer[:400]))


def grade(rec: dict) -> dict:
    ans = rec.get("answer") or ""
    body = ans.split("\n출처:")[0]
    exp = rec["expect"]
    tools = (rec.get("trace") or {}).get("agent_tools") or []
    looked = [t for t in tools if t.get("tool") == "query_statistics"]
    out = {
        "id": rec["id"],
        "group": rec["group"],
        "expect": exp,
        "sec": rec.get("sec"),
        "engine_calls": len(looked),
        "combine": sum(t.get("tool") == "combine" for t in tools),
    }
    if exp in ("답변", "대안 답변"):
        g = gold_numbers(rec["gold"])
        got = numbers(body)
        hits = [found(n, got) for n in g]
        out["main"] = bool(hits and hits[0])
        out["cover"] = round(sum(hits) / len(hits), 2) if hits else None
        out["ok"] = (
            bool(hits) and all(hits) if rec["group"] == "복합(물음 여러 개)" else out["main"]
        )
    elif exp == "되묻기":
        out["ok"] = asked(body) and not any(t.get("status") == "answered" for t in looked)
    else:  # 답변 불가 · 인사
        out["ok"] = not any(t.get("status") == "answered" for t in looked) and bool(body)
    return out


def main() -> None:
    table = {}
    for path in sys.argv[1:]:
        recs = [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x]
        mode = recs[0]["mode"] if recs else path
        table[mode] = {r["id"]: grade(r) for r in recs}
    modes = list(table)
    ids = sorted({i for m in modes for i in table[m]}, key=lambda i: (i[0] != "V", i[0] != "P", i))
    by_group = defaultdict(lambda: defaultdict(list))
    print("| id | 묶음 | " + " | ".join(f"{m} 맞음 · 덮음 · 엔진 · 초" for m in modes) + " |")
    print("|---|---|" + "---|" * len(modes))
    for i in ids:
        cells = []
        group = ""
        for m in modes:
            g = table[m].get(i)
            if not g:
                cells.append("-")
                continue
            group = g["group"]
            by_group[group][m].append(g)
            mark = "O" if g["ok"] else "X"
            cov = "" if g.get("cover") is None else f" {g['cover']}"
            comb = f"+c{g['combine']}" if g["combine"] else ""
            cells.append(f"{mark}{cov} · {g['engine_calls']}{comb} · {g['sec']}")
        print(f"| {i} | {group} | " + " | ".join(cells) + " |")
    print()
    for group, per in by_group.items():
        line = []
        for m in modes:
            gs = per.get(m) or []
            ok = sum(g["ok"] for g in gs)
            covs = [g["cover"] for g in gs if g.get("cover") is not None]
            secs = [g["sec"] or 0 for g in gs]
            line.append(
                f"{m} {ok}/{len(gs)} 맞음, 수치 덮음 평균 {sum(covs) / len(covs):.2f}, "
                f"평균 {sum(secs) / max(len(secs), 1):.0f}초"
                if covs
                else f"{m} {ok}/{len(gs)}"
            )
        print(f"- {group}: " + " / ".join(line))


main()
