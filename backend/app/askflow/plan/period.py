"""시점 꼴 → 실제 시점 (코드가 계산한다).

계획(LLM)은 시점을 정해진 꼴로만 적는다: 꼴(kind) + 필요한 숫자(N, 달, 사용자가 말한 연도).
'작년'을 2025로 바꾸는 일은 여기서 한다 (상대 연도 원칙: LLM은 표현 · 종류 · N, 계산은 코드).

기준 (12/05, 골든셋 관례와 맞춤):
- 달력 기준: last_year · years_ago('N년 전', '재작년') · this_year · last_month,
  month_of · month_range · quarter 의 years_ago(0 = 올해, 1 = 작년)
- 표 기준: latest · last_n_years('최근 N년' = 표에 있는 마지막 해부터 N개) · last_n_months · since
- latest 기본: 월별 자료가 있으면 최신 달, 없으면 최신 해 (결정 B5: 연도 없는 질문은 올해 월별까지)
- 시점 하나를 묻는데 표에 없으면 가장 가까운 시점으로 바꾸고 changed 에 밝힌다 (결정 B4).
  여러 시점(범위)은 있는 것만 쓰고 없는 것은 missing 으로 알린다.
- 분기: 표에 분기 자료(YYYYQQ)가 있으면 그것, 없으면 월 3개
"""

from dataclasses import dataclass, field
from datetime import date
from typing import Any

KINDS: dict[str, tuple[str, ...]] = {
    # kind: 필수 필드
    "latest": (),
    "year": ("year",),
    "month": ("year", "month"),
    "range": ("from", "to"),
    "this_year": (),
    "last_year": (),
    "years_ago": ("n",),
    "last_n_years": ("n",),
    "since": ("year",),
    "years_from": ("year", "n"),
    "all": (),
    # 12/05 추가 (H3): 연도는 사용자가 말한 year, 아니면 years_ago(0 = 올해, 1 = 작년)
    "month_of": ("month",),
    "month_range": ("from_month", "to_month"),
    "quarter": ("quarter",),
    "last_month": (),
    "last_n_months": ("n",),
    "same_month_last_year": (),
}
OPTIONAL = {
    "month_of": ("year", "years_ago"),
    "month_range": ("year", "years_ago"),
    "quarter": ("year", "years_ago"),
}
NOTES = {  # 계획 프롬프트에 보여 줄 뜻 (사용자 말 → 꼴)
    "latest": "연도를 말하지 않음 → 최신 (월별 자료가 있으면 최신 달)",
    "year": "사용자가 연도를 숫자로 말함",
    "month": "사용자가 연도와 달을 숫자로 말함",
    "range": "사용자가 말한 두 연도 사이",
    "this_year": "올해",
    "last_year": "작년",
    "years_ago": "N년 전 · 재작년(n=2) — 달력 기준",
    "last_n_years": "최근 N년 · 몇 년 사이(N을 말하지 않으면 5, assumptions 에 적기)",
    "since": "그 연도부터 지금까지",
    "years_from": "그 연도부터 N년: '2000년부터 5년' = year 2000 · n 5 (끝 연도는 코드가 계산)",
    "all": "전체 기간",
    "month_of": "달 하나: 작년 12월 = month 12 · years_ago 1, 올해 3월 = month 3",
    "month_range": "달 범위: 작년 1~3월 = from_month 1 · to_month 3 · years_ago 1, 상반기 = 1~6",
    "quarter": "분기: 작년 3분기 = quarter 3 · years_ago 1",
    "last_month": "지난달",
    "last_n_months": "최근 N개월",
    "same_month_last_year": "전년 같은 달 (최신 달과 비교할 때)",
}
GRAINS = ("year", "month")  # latest 에서만: 연간 최신 / 월별 최신
MAX_N = 100


@dataclass
class Resolved:
    grain: str  # "year" | "month" | "quarter"
    periods: list[int]  # 연간 2025, 월별 202611, 분기 202603
    missing: list[int] = field(default_factory=list)  # 요청했지만 표에 없는 시점
    note: str | None = None
    changed: str | None = None  # 없는 시점을 가까운 시점으로 바꿨으면 그 설명 (대안 답변)


def spec_errors(spec: Any) -> list[str]:
    """시점 꼴 검사. 틀린 곳을 말로 돌려준다 (계획 다시 쓰기에 넘김)."""
    if not isinstance(spec, dict):
        return ["시점은 {kind: ...} 꼴이어야 함"]
    kind = spec.get("kind")
    if kind not in KINDS:
        return [f"시점 kind '{kind}'는 없음. 가능: {', '.join(KINDS)}"]
    errors = []
    for key in KINDS[kind] + tuple(k for k in OPTIONAL.get(kind, ()) if k in spec):
        value = spec.get(key)
        if not isinstance(value, int) or isinstance(value, bool):
            errors.append(f"시점 {kind}: '{key}'는 정수여야 함")
    if isinstance(spec.get("n"), int) and not 1 <= spec["n"] <= MAX_N:
        errors.append(f"시점 {kind}: n은 1~{MAX_N}")
    for key in ("month", "from_month", "to_month"):
        if isinstance(spec.get(key), int) and not 1 <= spec[key] <= 12:
            errors.append(f"시점 {kind}: {key}는 1~12")
    if isinstance(spec.get("quarter"), int) and not 1 <= spec["quarter"] <= 4:
        errors.append("시점 quarter: quarter는 1~4")
    if isinstance(spec.get("years_ago"), int) and not 0 <= spec["years_ago"] <= MAX_N:
        errors.append(f"시점 {kind}: years_ago는 0~{MAX_N}")
    if kind == "range" and all(isinstance(spec.get(k), int) for k in ("from", "to")):
        if spec["from"] > spec["to"]:
            errors.append("시점 range: from이 to보다 큼")
    if kind == "month_range" and all(isinstance(spec.get(k), int) for k in KINDS[kind]):
        if spec["from_month"] > spec["to_month"]:
            errors.append("시점 month_range: from_month가 to_month보다 큼")
    if "grain" in spec and spec["grain"] not in GRAINS:
        errors.append(f"시점 grain은 {GRAINS} 중 하나")
    return errors


def _annual(available: dict[str, list[int]]) -> list[int]:
    for se in ("A", "F"):  # A 연간, F 다년 주기(총조사 등)
        if available.get(se):
            return sorted(available[se])
    return []


def _year_of(spec: dict, today: date) -> int:
    if isinstance(spec.get("year"), int):
        return spec["year"]
    return today.year - spec.get("years_ago", 0)


def resolve(spec: dict[str, Any], available: dict[str, list[int]], today: date) -> Resolved:
    """spec 을 표의 수록 시점(available: prd_se → 시점 목록) 안의 실제 시점으로."""
    if errs := spec_errors(spec):
        raise ValueError("; ".join(errs))
    kind = spec["kind"]
    years = _annual(available)
    months = sorted(available.get("M") or [])
    quarters = sorted(available.get("Q") or [])

    if kind == "latest":
        if spec.get("grain") != "year" and months:
            return Resolved("month", [months[-1]])
        if years:
            return Resolved("year", [years[-1]])
        return Resolved("month", [months[-1]] if months else [], note="자료 없음")
    if kind == "this_year":
        if today.year in years:
            return Resolved("year", [today.year])
        ytd = [m for m in months if m // 100 == today.year]
        if ytd:
            return Resolved("month", ytd, note=f"{today.year}년은 연간 값이 없어 1월~최신 달")
        return _one("year", today.year, years, "올해")
    if kind == "last_year":
        return _one("year", today.year - 1, years, "작년")
    if kind == "years_ago":
        return _one("year", today.year - spec["n"], years, f"{spec['n']}년 전")
    if kind == "year":
        return _one("year", spec["year"], years, f"{spec['year']}년")
    if kind in ("month", "month_of"):
        return _one("month", _year_of(spec, today) * 100 + spec["month"], months, "그 달")
    if kind == "month_range":
        y = _year_of(spec, today)
        want = [y * 100 + m for m in range(spec["from_month"], spec["to_month"] + 1)]
        return _pick("month", want, months)
    if kind == "quarter":
        return _quarter(_year_of(spec, today), spec["quarter"], quarters, months)
    if kind == "last_month":
        y, m = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
        return _one("month", y * 100 + m, months, "지난달")
    if kind == "last_n_months":
        return Resolved("month", months[-spec["n"] :])
    if kind == "same_month_last_year":
        if not months:
            return Resolved("month", [], note="월별 자료가 없는 표")
        return _one("month", months[-1] - 100, months, "전년 같은 달")

    if not years:
        return Resolved("year", [], note="연간 자료가 없는 표")
    anchor = years[-1]  # '최근 N년' · 'N년부터'의 끝 = 표의 마지막 해
    if kind == "last_n_years":
        return _pick("year", list(range(anchor - spec["n"] + 1, anchor + 1)), years)
    if kind == "range":
        return _pick("year", list(range(spec["from"], spec["to"] + 1)), years)
    if kind == "years_from":
        return _pick("year", list(range(spec["year"], spec["year"] + spec["n"] + 1)), years)
    if kind == "since":
        return _pick("year", list(range(spec["year"], anchor + 1)), years)
    return Resolved("year", years)  # all


def _quarter(y: int, q: int, quarters: list[int], months: list[int]) -> Resolved:
    if quarters:
        return _one("quarter", y * 100 + q, quarters, "그 분기")
    got = _pick("month", [y * 100 + m for m in range(q * 3 - 2, q * 3 + 1)], months)
    got.note = (got.note + "; " if got.note else "") + "분기 자료가 없어 월 3개"
    return got


def _one(grain: str, want: int, have: list[int], label: str) -> Resolved:
    """시점 하나: 있으면 그것, 없으면 가장 가까운 시점(같은 거리면 이전)으로 바꾸고 밝힌다 (B4)"""
    if want in have:
        return Resolved(grain, [want])
    if not have:
        return Resolved(grain, [], missing=[want], note="자료 없음")
    near = min(have, key=lambda p: (_gap(p, want, grain), p > want))
    return Resolved(
        grain, [near], missing=[want], changed=f"{label}({want}) 자료가 없어 가장 가까운 {near} 값"
    )


def _gap(p: int, want: int, grain: str) -> int:
    if grain == "year":
        return abs(p - want)
    unit = 12 if grain == "month" else 4
    return abs((p // 100 - want // 100) * unit + (p % 100 - want % 100))


def _pick(grain: str, wanted: list[int], have: list[int], note: str | None = None) -> Resolved:
    """여러 시점: 총조사처럼 사이 연도가 없는 게 정상인 표도 있다.
    있는 것만 쓰고 없는 것은 알린다."""
    have_set = set(have)
    got = [p for p in wanted if p in have_set]
    missing = [p for p in wanted if p not in have_set]
    if missing and len(wanted) > 1 and got:
        extra = f"없는 시점 {missing[0]}~{missing[-1]} 중 {len(missing)}개"
        note = f"{note}; {extra}" if note else extra
    return Resolved(grain, got, missing, note)
