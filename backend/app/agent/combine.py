"""combine 도구 (경로 1 · 나누기 실험, exp/integrated-1206).

대화 계층이 질문을 나눠 엔진을 여러 번 부른 뒤, 결과 값끼리 엮는 계산을 코드가 한다.
LLM 은 어떤 값(ref)을 어떤 연산으로 엮을지만 고르고, 숫자는 여기서만 만든다.
"""

from __future__ import annotations

from typing import Any

OPS = {
    "sum": "합",
    "diff": "차이",
    "ratio": "비",
    "percent": "비율",
    "per_1000": "천 명당",
    "pct_change": "증감률",
    "multiple": "배수",
}
TWO = {"diff", "ratio", "percent", "per_1000", "pct_change", "multiple"}


def _num(v: float, digits: int) -> str:
    if digits == 0:
        return f"{round(v):,}"
    return f"{v:,.{digits}f}"


def run(
    spec: dict[str, Any], refs: dict[str, dict[str, Any]], seen: set | None = None
) -> tuple[dict | None, str]:
    """(결과 {value, text, unit, where}, 문제) — 문제가 있으면 결과 None.

    seen: 이미 한 번 시점이 다르다고 알린 입력 묶음. 같은 묶음을 다시 보내면 계산하고 주의를 단다.
    """
    op = spec.get("op")
    ids = [i for i in spec.get("inputs") or [] if isinstance(i, str)]
    if op not in OPS:
        return None, f"모르는 op '{op}' — {', '.join(OPS)} 중 하나"
    missing = [i for i in ids if i not in refs]
    if missing:
        return None, f"없는 ref {missing} — 도구 결과의 cells 에 붙은 ref 만"
    items = [refs[i] for i in ids]
    if any(not isinstance(x.get("value"), (int, float)) for x in items):
        return None, "값이 숫자가 아닌 ref 가 있음"
    if op in TWO and len(items) != 2:
        return None, f"{op} 는 inputs 가 정확히 2개"
    if op == "sum" and len(items) < 2:
        return None, "sum 은 inputs 가 2개 이상"
    periods = {str(x.get("period")) for x in items if x.get("period")}
    warn = ""
    if op != "pct_change" and len(periods) > 1:
        key = (op, tuple(ids))
        if seen is None or key not in seen:
            if seen is not None:
                seen.add(key)
            return None, (
                f"값의 시점이 다름 {sorted(periods)} — 같은 시점(예: 두 자료가 모두 있는 해)으로 "
                "다시 조회해 "
                "맞출 것. 맞출 수 없으면 같은 inputs 로 다시 보내면 계산하고 시점 차이를 알린다"
            )
        warn = f"시점이 다른 값끼리 계산함: {sorted(periods)}"
    vals = [float(x["value"]) for x in items]
    units = {x.get("unit") or "" for x in items}
    a, b = vals[0], vals[-1]
    if op in ("ratio", "percent", "per_1000", "pct_change", "multiple") and (
        b == 0 if op != "pct_change" else a == 0
    ):
        return None, "0으로 나눔"
    if op == "sum":
        value, unit = sum(vals), (units.pop() if len(units) == 1 else "")
        digits = 0 if all(v.is_integer() for v in vals) else 2
    elif op == "diff":
        value, unit = a - b, (units.pop() if len(units) == 1 else "")
        unit = "%p" if unit == "%" else unit
        digits = 0 if a.is_integer() and b.is_integer() else 2
    elif op == "ratio":
        value, unit, digits = a / b, "", 4
    elif op == "multiple":
        value, unit, digits = a / b, "배", 2
    elif op == "percent":
        value, unit, digits = a / b * 100, "%", 2
    elif op == "per_1000":
        value, unit, digits = a / b * 1000, "", 2
    else:  # pct_change
        value, unit, digits = (b - a) / a * 100, "%", 2
    text = _num(value, digits) + unit
    how = f" {OPS[op]} ← " + " , ".join(f"{x.get('where')} {x.get('text')}" for x in items)
    out = {"value": value, "text": text, "unit": unit, "how": how.strip()}
    if warn:
        out["warning"] = warn
    return out, ""
