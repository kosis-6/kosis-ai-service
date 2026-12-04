"""응답의 수치와 조건을 평가 정답과 비교하고 지표를 집계한다."""

import re
from typing import Any

from scripts.evaluation import oracle_cases

NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def body(answer: str) -> str:
    return "\n".join(
        line for line in answer.splitlines() if not line.startswith(("출처", "통계표"))
    )


def numbers(text: str) -> list[float]:
    return [float(n.replace(",", "")) for n in NUMBER.findall(text)]


def has_value(nums: list[float], value: float, digits: int) -> bool:
    tol = 0.5 * 10**-digits + 1e-9
    return any(abs(abs(n) - abs(round(value, digits))) <= tol for n in nums)


def has_word(text: str, pattern: str) -> bool:
    return re.search(pattern, text) is not None


def trend_conflict(text: str, trends: dict[str, dict[int, float]]) -> str:
    for word, ok in [("매년 증가", lambda a, b: b > a), ("매년 감소", lambda a, b: b < a)]:
        for sentence in (x for x in re.split(r"(?<=다\.)\s*", text) if word in x):
            named = {k: v for k, v in trends.items() if k in sentence} or trends
            for label, s in named.items():
                ys = sorted(s)
                bad = [y for a, y in zip(ys, ys[1:], strict=False) if not ok(s[a], s[y])]
                if bad:
                    return f"'{word}'라고 했지만 {label} {', '.join(map(str, bad))}년은 아님"
    return ""


def hallucinated(answer: str) -> bool:
    text = "\n".join(line for line in body(answer).splitlines() if not line.startswith("※"))
    text = re.sub(r"\d+\s*(?:년|월|일)|'[^']*'", "", text)
    return any(not (n.is_integer() and 1900 <= n <= 2100) for n in numbers(text))


def grade_case(row: dict[str, str], gold: dict[str, str]) -> dict[str, Any]:
    qid, answer = row["id"], row.get("answer") or ""
    text = body(answer)
    first = text.split("\n\n")[0]
    action = row.get("action", "")
    allowed = {a.strip() for a in gold["allowed_action"].split(",")}
    out: dict[str, Any] = {
        "id": qid,
        "question": row["question"],
        "answer": answer,
        "action": action,
        "expected_action": gold["allowed_action"],
        "action_ok": action in allowed,
        "table_ok": {"True": True, "False": False}.get(row.get("표 선택", "")),
        "tables": row.get("tables", ""),
        "quality": row.get("quality", ""),
    }

    if qid in oracle_cases.EXCEPTIONS:
        notice_ok = all(has_word(answer, p) for p in oracle_cases.EXCEPTIONS[qid])
        halluc = hallucinated(answer) and not (action == "답변" and "답변" in allowed)
        score = (1.0 if notice_ok else 0.5) if out["action_ok"] and not halluc else 0.0
        out.update(
            kind="예외",
            basis="기대 행동: " + gold["allowed_action"],
            expect="안내: " + ", ".join(oracle_cases.EXCEPTIONS[qid]),
            notice_ok=notice_ok,
            hallucinated=halluc,
            score=score,
            reason=""
            if score == 1
            else (
                "숫자를 지어냄"
                if halluc
                else "기대 행동 아님"
                if not out["action_ok"]
                else "안내 문장 없음"
            ),
        )
        return out

    spec = oracle_cases.ORACLES[qid]()
    nums = numbers(text)
    hits = [(label, v, d, has_value(nums, v, d)) for label, v, d in spec.get("values", [])]
    name_hits = [(n, n in first) for n in spec.get("names", [])]
    cond_hits = [(c, has_word(text, c)) for c in spec.get("cond", [])]
    notice = spec.get("notice", [])
    conflict = trend_conflict(text, spec.get("trends", {}))

    checks = [h for *_, h in hits] + [h for _, h in name_hits]
    if not out["action_ok"]:
        score, reason = 0.0, f"기대 행동 아님 ({action})"
    elif checks and all(checks) and not conflict:
        score, reason = 1.0, ""
    elif conflict or (checks and sum(checks) >= len(checks) / 2):
        missing = [str(lbl) for lbl, _, _, h in hits if not h] + [n for n, h in name_hits if not h]
        score, reason = 0.5, conflict or f"빠진 값: {', '.join(missing[:5])}"
    elif not checks:
        score, reason = (
            (1.0, "") if all(has_word(answer, p) for p in notice) else (0.5, "안내 문장 없음")
        )
    else:
        missing = [str(lbl) for lbl, _, _, h in hits if not h] + [n for n, h in name_hits if not h]
        score, reason = 0.0, f"빠진 값: {', '.join(missing[:5])}"

    out.update(
        kind="정상" if int(qid[1:]) <= 45 else "예외",
        basis=spec["basis"],
        expect="; ".join(
            [f"{lbl}={_fmt(v, d)}{'' if h else ' ✗'}" for lbl, v, d, h in hits]
            + [f"{n}{'' if h else ' ✗'}" for n, h in name_hits]
        ),
        cond_ok=all(h for _, h in cond_hits) if cond_hits else None,
        cond_missing=[c for c, h in cond_hits if not h],
        values_ok=(all(checks) and not conflict) if checks else None,
        notice_ok=all(has_word(answer, p) for p in notice) if notice else None,
        notice_missing=[p for p in notice if not has_word(answer, p)],
        conflict=conflict,
        hallucinated=False,
        score=score,
        reason=reason,
    )
    return out


def _fmt(v: float, d: int) -> str:
    return f"{v:,.{d}f}"


def rate(items: list[bool]) -> str:
    return f"{sum(items) / len(items) * 100:.1f}% ({sum(items)}/{len(items)})" if items else "-"


def mean(items: list[float]) -> str:
    return f"{sum(items) / len(items) * 100:.1f}% ({sum(items):g}/{len(items)})" if items else "-"


def metrics(
    rows: list[dict[str, Any]], golds: dict[str, dict[str, str]]
) -> list[tuple[str, str, str]]:
    normal = [r for r in rows if int(r["id"][1:]) <= 45]
    tail = [r for r in rows if int(r["id"][1:]) > 45]
    unanswerable = [r for r in rows if golds[r["id"]]["answerable"] in ("불가", "명확화")]
    data_rows = [r for r in rows if r.get("cond_ok") is not None]
    calc_rows = [
        r
        for r in data_rows
        if r["cond_ok"] and r["table_ok"] is not False and r["values_ok"] is not None
    ]
    quality = [int(r["quality"]) for r in rows if str(r.get("quality", "")).strip().isdigit()]
    return [
        (
            "최종 정답률",
            mean([r["score"] for r in rows]),
            "채점한 문항의 최종 점수 평균 (부분 정답 0.5 반영)",
        ),
        (
            "정상 문항 정답률",
            mean([r["score"] for r in normal]),
            "데이터로 답해야 하는 s01~s45 점수 평균",
        ),
        (
            "예외 대응 정답률",
            rate([r["action_ok"] for r in tail]),
            "s46~s60에서 기대한 행동을 한 비율",
        ),
        (
            "환각률",
            rate([r["hallucinated"] for r in unanswerable]),
            "답할 수 없는 문항에서 숫자를 지어낸 비율",
        ),
        (
            "표 선택 정확도",
            rate([r["table_ok"] for r in rows if r["table_ok"] is not None]),
            "정답을 찾을 수 있는 표를 고른 비율",
        ),
        (
            "조건 추출 정확도",
            rate([r["cond_ok"] for r in data_rows]),
            "지역·시점·항목·분류가 답변에 맞게 들어간 비율",
        ),
        (
            "계산 정확도",
            rate([r["values_ok"] for r in calc_rows]),
            "조건·표가 맞은 문항 중 값까지 맞은 비율",
        ),
        (
            "해석 고지율",
            rate([r["notice_ok"] for r in rows if r.get("notice_ok") is not None]),
            "필수 고지를 답변에 밝힌 비율",
        ),
        (
            "자연어 품질 점수",
            f"{sum(quality) / len(quality):.2f} / 2 ({len(quality)}문항)" if quality else "미채점",
            "사람이 결과 CSV quality 칸(0~2)을 채운 문항 평균",
        ),
    ]
