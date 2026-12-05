import argparse
import csv
from importlib import import_module
from pathlib import Path
from typing import Any

from scripts.evaluation import oracle_cases, oracle_grading

GOLDEN = Path("eval/golden_sheet.csv")


OUT_DIR = Path("data/eval")


def report(src: Path, rows: list[dict[str, Any]], golds: dict[str, dict[str, str]]) -> str:
    mark = {True: "○", False: "✗", None: "-"}
    lines = [
        f"# 정답 재계산 채점: {src.name}",
        "",
        "- DB: PostgreSQL (pandas로 직접 계산, 서비스 계산 코드 미사용)",
        f"- 문항: {len(rows)}개",
        "",
        "## 지표",
        "",
        "| 지표 | 값 | 정의 |",
        "|---|---|---|",
    ]
    lines += [f"| {n} | {v} | {d} |" for n, v, d in oracle_grading.metrics(rows, golds)]
    lines += [
        "",
        "## 문항별 요약",
        "",
        "| id | 점수 | 행동 | 표 | 조건 | 값 | 고지 | 사유 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        lines.append(
            f"| {r['id']} | {r['score']:g} | {mark[r['action_ok']]} | {mark[r['table_ok']]} | "
            f"{mark[r.get('cond_ok')]} | {mark[r.get('values_ok')]}"
            f" | {mark[r.get('notice_ok')]} | {r['reason']} |"
        )
    lines += ["", "## 문항별 상세 (질문 → 서비스 답변 → pandas 정답 → 채점)", ""]
    for r in rows:
        lines += [
            "---",
            "",
            f"### {r['id']} · 점수 {r['score']:g}",
            "",
            f"**질문** {r['question']}",
            "",
            "**서비스 답변**",
            "",
            "```text",
            (r["answer"] or "(답변 없음)").rstrip(),
            "```",
            "",
            f"**pandas 정답** {r['basis']}",
            "",
            f"- {r['expect'] or '-'}",
            "",
            "**채점**",
            "",
            f"- 행동: {r['action']} (기대 {r['expected_action']}) {mark[r['action_ok']]}",
            f"- 표 선택: {r['tables'] or '-'} {mark[r['table_ok']]}",
        ]
        if r.get("cond_ok") is not None:
            lines.append(
                f"- 조건 추출: {mark[r['cond_ok']]}"
                + (f" (빠짐: {', '.join(r['cond_missing'])})" if r["cond_missing"] else "")
            )
            lines.append(
                f"- 값: {mark[r['values_ok']]}" + (f" — {r['conflict']}" if r["conflict"] else "")
            )
        if r.get("notice_ok") is not None:
            lines.append(
                f"- 해석 고지: {mark[r['notice_ok']]}"
                + (
                    f" (빠짐: {', '.join(r.get('notice_missing', []))})"
                    if r.get("notice_missing")
                    else ""
                )
            )
        if r["kind"] == "예외" and r["id"] in oracle_cases.EXCEPTIONS:
            lines.append(f"- 숫자 지어냄: {'예' if r['hallucinated'] else '아니오'}")
        lines += [f"- **점수 {r['score']:g}**" + (f" — {r['reason']}" if r["reason"] else ""), ""]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="시트 골든셋 정답 재계산 채점")
    parser.add_argument("result", type=Path, help="eval_golden.py 결과 CSV (시트 60문항)")
    args = parser.parse_args()

    golds = {r["id"]: r for r in csv.DictReader(GOLDEN.open(encoding="utf-8-sig"))}
    results = [
        r for r in csv.DictReader(args.result.open(encoding="utf-8-sig")) if r["id"] in golds
    ]
    rows = [oracle_grading.grade_case(r, golds[r["id"]]) for r in results]

    stem = OUT_DIR / f"oracle_{args.result.stem}"
    stem.with_suffix(".md").write_text(report(args.result, rows, golds), encoding="utf-8")
    fields = [
        "id",
        "kind",
        "score",
        "action_ok",
        "table_ok",
        "cond_ok",
        "values_ok",
        "notice_ok",
        "hallucinated",
        "reason",
        "question",
        "basis",
        "expect",
        "answer",
    ]
    with stem.with_suffix(".csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    for name, value, _ in oracle_grading.metrics(rows, golds):
        print(f"{name:<10} {value}")
    print(f"\n저장: {stem}.md, {stem}.csv")


_MOVED = {
    "grade_case": "scripts.evaluation.oracle_grading",
    "metrics": "scripts.evaluation.oracle_grading",
    "s01": "scripts.evaluation.oracle_demographics",
    "s02": "scripts.evaluation.oracle_demographics",
    "s03": "scripts.evaluation.oracle_demographics",
    "s04": "scripts.evaluation.oracle_demographics",
    "s05": "scripts.evaluation.oracle_demographics",
    "s06": "scripts.evaluation.oracle_demographics",
    "s07": "scripts.evaluation.oracle_demographics",
    "s08": "scripts.evaluation.oracle_demographics",
    "s09": "scripts.evaluation.oracle_demographics",
    "s10": "scripts.evaluation.oracle_demographics",
    "s11": "scripts.evaluation.oracle_demographics",
    "s12": "scripts.evaluation.oracle_demographics",
    "s13": "scripts.evaluation.oracle_demographics",
    "s14": "scripts.evaluation.oracle_demographics",
    "s15": "scripts.evaluation.oracle_demographics",
    "s16": "scripts.evaluation.oracle_demographics",
    "s17": "scripts.evaluation.oracle_demographics",
    "s18": "scripts.evaluation.oracle_demographics",
    "s19": "scripts.evaluation.oracle_demographics",
    "s20": "scripts.evaluation.oracle_demographics",
    "s21": "scripts.evaluation.oracle_demographics",
    "s22": "scripts.evaluation.oracle_demographics",
    "s23": "scripts.evaluation.oracle_demographics",
    "s24": "scripts.evaluation.oracle_demographics",
    "s25": "scripts.evaluation.oracle_households",
    "s26": "scripts.evaluation.oracle_households",
    "s27": "scripts.evaluation.oracle_households",
    "s28": "scripts.evaluation.oracle_households",
    "s29": "scripts.evaluation.oracle_households",
    "s30": "scripts.evaluation.oracle_households",
    "s31": "scripts.evaluation.oracle_households",
    "s32": "scripts.evaluation.oracle_households",
    "s33": "scripts.evaluation.oracle_households",
    "s34": "scripts.evaluation.oracle_households",
    "s35": "scripts.evaluation.oracle_households",
    "s36": "scripts.evaluation.oracle_households",
    "s37": "scripts.evaluation.oracle_households",
    "s38": "scripts.evaluation.oracle_households",
    "s39": "scripts.evaluation.oracle_households",
    "s40": "scripts.evaluation.oracle_households",
    "s41": "scripts.evaluation.oracle_households",
    "s42": "scripts.evaluation.oracle_households",
    "s43": "scripts.evaluation.oracle_households",
    "s44": "scripts.evaluation.oracle_households",
    "s45": "scripts.evaluation.oracle_households",
    "s51": "scripts.evaluation.oracle_households",
    "s56": "scripts.evaluation.oracle_households",
    "s58": "scripts.evaluation.oracle_households",
    "s60": "scripts.evaluation.oracle_households",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


if __name__ == "__main__":
    main()
