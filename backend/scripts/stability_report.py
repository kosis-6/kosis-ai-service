"""답 흔들림 실험 분석 (exp/integrated-1206, 12/06).

python scripts/stability_report.py <e1.jsonl> [질문셋.csv] > 보고.md

실행마다 단계별 지문을 만들고(순서는 무시), 문항 안에서 몇 가지로 갈렸는지 센다.
단계: 갈래 → 나누기 → 지역 → 표 → 계획 → 칸 → facts 숫자 → 답 숫자 → 행동
'처음 갈린 단계'는 차이가 난 첫 단계다. 정답 검사는 integ_grade 방식과 같다.
"""

import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from devset_grade import numbers, same_number  # noqa: E402

STAGES = ["route", "split", "region", "table", "plan", "cells", "facts", "answer_nums", "behavior"]
KO = {
    "route": "갈래(Jev)",
    "split": "나누기(Qwen)",
    "region": "지역(코드)",
    "table": "표 고르기(Qwen)",
    "plan": "계산 계획(Sonnet)",
    "cells": "칸 고르기(Qwen)",
    "facts": "계산 결과",
    "answer_nums": "답의 숫자(Sonnet)",
    "behavior": "행동",
}


UNIT = re.compile(r",?\s*unit=[^,)]*")  # 칸 단위 표기(None · '명')는 같은 칸이다


def canon(x) -> str:
    return json.dumps(x, ensure_ascii=False, sort_keys=True, default=str)


def region_names(region):
    """계획의 지역은 {"names": [...]} 이거나 문자열 · 목록일 수 있다"""
    if isinstance(region, dict):
        return sorted(str(x) for x in region.get("names") or []) or region
    if isinstance(region, list):
        return sorted(str(x) for x in region)
    return region


def plan_sig(plan: dict) -> list:
    """계획에서 자유 글(measure · id · restated)을 빼고 실제 조회 조건만"""
    vals = []
    for v in plan.get("values") or []:
        bd = v.get("breakdown") or {}
        vals.append(
            (
                v.get("table"),
                canon(region_names(v.get("region"))),
                canon(v.get("period")),
                bd.get("sex"),
                canon(bd.get("age")),
                tuple(sorted(bd.get("other") or [])),
                v.get("unit_kind"),
            )
        )
    ops = sorted(s.get("op") or "" for s in plan.get("steps") or [] if isinstance(s, dict))
    return [plan.get("status"), sorted(vals), ops]


def body(answer: str) -> str:
    return (answer or "").split("\n출처:")[0]


def evidence_nums(r: dict) -> list:
    """근거(엔진 결과 칸 · combine 결과)에 있는 숫자"""
    texts = []
    for t in r.get("tools") or []:
        for res in t.get("results") or []:
            texts += [str(c) for c in res.get("cells") or []]
        if t.get("tool") == "combine" and t.get("text"):
            texts.append(str(t["text"]))
    return [n for n in numbers(" ; ".join(texts)) if not n.date]


def answer_nums(r: dict) -> list:
    """답에 실린 숫자 중 근거에서 온 것만 (설명용 숫자 · 날짜는 뺀다)"""
    ev = evidence_nums(r)
    got = [n for n in numbers(body(r.get("answer") or "")) if not n.date]
    return sorted({round(n.value, 4) for n in got if any(same_number(e, n) for e in ev)})


def fingerprint(r: dict) -> dict:
    tools = r.get("tools") or []
    eng = r.get("engine") or []
    route = r.get("route") or {}
    q = [t for t in tools if t.get("tool") == "query_statistics"]
    return {
        "route": (route.get("route"), route.get("relation")),
        "split": (
            len(q),
            tuple(sorted(t.get("op") or "" for t in tools if t.get("tool") == "combine")),
        ),
        "region": tuple(
            sorted(
                canon(t.get("official") or t.get("candidates") or t.get("status"))
                for t in tools
                if t.get("tool") == "resolve_region"
            )
        ),
        "table": tuple(sorted(str(e["pick"].get("tbl_id")) for e in eng)),
        "plan": canon(sorted(canon(plan_sig(e.get("plan") or {})) for e in eng)),
        "cells": canon(
            sorted(
                canon(
                    sorted(
                        (v.get("table"), UNIT.sub("", str(v.get("spec"))))
                        for v in (e.get("cells") or {}).values()
                    )
                )
                for e in eng
            )
        ),
        "facts": canon(
            sorted(
                sorted(
                    str(c.get("value"))
                    for s in ((e.get("facts") or {}).get("shown") or [])
                    for c in s.get("cells") or []
                )
                for e in eng
            )
        ),
        "answer_nums": canon(answer_nums(r)),
        "behavior": r.get("status"),
    }


def gold_nums(gold: str):
    head = re.split(r"\s허용\s*:", gold or "")[0]
    return [n for n in numbers(head) if not n.date][:6]


def correct(r: dict, row: dict | None) -> bool | None:
    if not row:
        return None
    exp = row.get("expect") or row.get("기대 행동")
    gold = row.get("gold") or row.get("정답 수치")
    tools = r.get("tools") or []
    answered = any(
        t.get("tool") == "query_statistics" and t.get("status") == "answered" for t in tools
    )
    ans = body(r.get("answer") or "")
    if exp in ("답변", "대안 답변"):
        g = gold_nums(gold)
        got = [n for n in numbers(ans) if not n.date]
        hits = [any(same_number(n, x) for x in got) for n in g]
        if not hits:
            return None
        return all(hits) if row.get("group") == "복합(물음 여러 개)" else hits[0]
    if exp == "되묻기":
        return r.get("status") == "clarify" and not answered
    return not answered and bool(ans)


def main() -> None:
    recs = [json.loads(x) for x in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines() if x]
    rows = {}
    if len(sys.argv) > 2:
        for row in csv.DictReader(Path(sys.argv[2]).open(encoding="utf-8-sig")):
            rows[row.get("id") or row.get("문항 ID")] = row
    by_q = defaultdict(list)
    for r in recs:
        if r.get("status") != "error":
            by_q[r["id"]].append(r)
    errors = Counter(r["id"] for r in recs if r.get("status") == "error")

    first_div = Counter()
    stage_div = Counter()
    kinds = Counter()
    lines = []
    for qid in sorted(by_q):
        runs = sorted(by_q[qid], key=lambda r: r["run"])
        fps = [fingerprint(r) for r in runs]
        distinct = {s: len({canon(f[s]) for f in fps}) for s in STAGES}
        div = [s for s in STAGES if distinct[s] > 1]
        for s in div:
            stage_div[s] += 1
        first = div[0] if div else "-"
        first_div[first] += 1
        oks = [correct(r, rows.get(qid)) for r in runs]
        known = [o for o in oks if o is not None]
        unstable_final = distinct["answer_nums"] > 1 or distinct["behavior"] > 1
        if not known:
            kind = "정답 대조 없음"
        elif all(known):
            kind = "늘 맞음" + (" (답은 흔들림)" if unstable_final else "")
        elif not any(known):
            kind = "늘 틀림" + (" (답은 흔들림)" if unstable_final else "")
        else:
            kind = "맞다 틀렸다 함"
        kinds[kind] += 1
        mark = "".join("O" if o else ("X" if o is not None else "?") for o in oks)
        cells = " | ".join(str(distinct[s]) if distinct[s] > 1 else "·" for s in STAGES)
        group = (rows.get(qid) or {}).get("group", "")
        lines.append(
            f"| {qid} | {group} | {len(runs)} | {mark} | {cells} | {KO.get(first, first)} |"
        )

    n = len(by_q)
    print(
        f"# 답 흔들림 실험 E1 — {n}문항, 실행 {sum(len(v) for v in by_q.values())}번"
        + (f", 오류 {sum(errors.values())}번" if errors else "")
    )
    print()
    print("## 문항 묶음")
    for k, v in kinds.most_common():
        print(f"- {k}: {v}")
    print()
    print("## 단계별로 갈린 문항 수 (실행끼리 지문이 2가지 이상)")
    print("| 단계 | 갈린 문항 | 처음 갈린 단계인 문항 |")
    print("|---|---|---|")
    for s in STAGES:
        print(f"| {KO[s]} | {stage_div[s]} | {first_div[s]} |")
    print(f"| (모두 같음) | | {first_div['-']} |")
    print()
    print("## 문항별 (숫자 = 갈린 가지 수, · = 모든 실행이 같음)")
    print("| id | 묶음 | 실행 | 정답 | " + " | ".join(KO[s] for s in STAGES) + " | 처음 갈린 곳 |")
    print("|---|---|---|---|" + "---|" * len(STAGES) + "---|")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
