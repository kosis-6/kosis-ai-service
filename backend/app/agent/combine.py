"""검증된 조회 결과를 참조해 합계·차이·비율을 계산한다."""

from __future__ import annotations

from math import isfinite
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
SAME_UNIT = {"sum", "diff", "percent", "pct_change", "multiple"}


def _num(v: float, digits: int) -> str:
    if digits == 0:
        return f"{round(v):,}"
    return f"{v:,.{digits}f}"


def run(
    spec: dict[str, Any], refs: dict[str, dict[str, Any]], seen: set | None = None
) -> tuple[dict | None, str]:
    """연산 결과 또는 조회 담당 LLM에 돌려줄 오류 사유를 반환한다.

    기존 호출부가 넘기는 seen은 호환을 위해 받는다. 재시도에도 같은 검사를 적용한다.
    """
    op = spec.get("op")
    ids = spec.get("inputs")
    if not isinstance(ids, list) or any(not isinstance(ref, str) for ref in ids):
        return None, "inputs에 조회 결과 ref 목록을 지정할 것"
    if not isinstance(op, str) or op not in OPS:
        return None, f"모르는 op '{op}' — {', '.join(OPS)} 중 하나"
    missing = [i for i in ids if i not in refs]
    if missing:
        return None, f"없는 ref {missing} — 조회 또는 계산 결과의 ref를 지정할 것"
    items = [refs[i] for i in ids]
    if op in TWO and len(items) != 2:
        return None, f"{op} 는 inputs 가 정확히 2개"
    if op == "sum" and len(items) < 2:
        return None, "sum 은 inputs 가 2개 이상"
    input_periods = [str(item.get("period") or "").strip() for item in items]
    periods = set(input_periods)
    if "" in periods:
        return None, "시점을 확인할 수 없는 값이 있음"
    if op != "pct_change" and len(periods) > 1:
        return None, f"값의 시점이 다름 {sorted(periods)} — 같은 시점으로 다시 조회할 것"
    units = {str(item.get("unit") or "").strip() for item in items}
    if op in SAME_UNIT and len(units) > 1:
        return None, f"값의 단위가 다름 {sorted(units)} — 같은 단위로 다시 조회할 것"

    raw_values = [item.get("value") for item in items]
    if any(type(value) not in (int, float) for value in raw_values):
        return None, "실수 또는 정수가 아닌 값이 있음"
    try:
        vals = [float(value) for value in raw_values]
    except OverflowError:
        return None, "계산 범위를 벗어난 값이 있음"
    if any(not isfinite(value) for value in vals):
        return None, "유한하지 않은 값이 있음"
    a, b = vals[0], vals[-1]
    if op in ("ratio", "percent", "per_1000", "pct_change", "multiple") and (
        b == 0 if op != "pct_change" else a == 0
    ):
        return None, "0으로 나눔"
    if op == "sum":
        value, unit = sum(vals), next(iter(units))
        digits = 0 if all(v.is_integer() for v in vals) else 2
    elif op == "diff":
        value, unit = a - b, next(iter(units))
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
    if not isfinite(value):
        return None, "계산 결과가 범위를 벗어남"
    text = _num(value, digits) + unit
    how = f" {OPS[op]} ← " + " , ".join(f"{x.get('where')} {x.get('text')}" for x in items)
    out = {
        "value": value,
        "text": text,
        "unit": unit,
        "how": how.strip(),
        "period": input_periods[0] if len(periods) == 1 else None,
        "inputs": ids.copy(),
    }
    if op == "pct_change":
        out["compared_periods"] = input_periods
    return out, ""
