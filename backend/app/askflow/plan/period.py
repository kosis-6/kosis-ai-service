"""시점 꼴 → 실제 시점 (코드가 계산한다).

계획(LLM)은 시점을 정해진 꼴로만 적는다: 꼴(kind) + 필요한 숫자(N, 달, 사용자가 말한 연도).
'작년'을 2025로 바꾸는 일은 여기서 한다 (상대 연도 원칙: LLM은 표현 · 종류 · N, 계산은 코드).

기준 (12/05, 골든셋 관례와 맞춤):
- 달력 기준: last_year · years_ago('N년 전', '재작년') · this_year · last_month,
  month_of · month_range · quarter 의 years_ago(0 = 올해, 1 = 작년)
- 표 기준: latest · last_n_years('최근 N년' = 표에 있는 마지막 해부터 N개) · last_n_months · since
- latest 기본: 월별 자료가 있으면 최신 달, 없으면 최신 해 (결정 B5: 연도 없는 질문은 올해 월별까지)
- 표 기준 시점은 오늘까지의 자료로만 센다 (12/07): 장래추계 표의 미래 연도는 빼고,
  사용자가 미래 · 추계를 원해 계획이 future: true 를 적었을 때만 넣는다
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
    by_year: bool = False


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
    if "future" in spec and not isinstance(spec["future"], bool):
        errors.append("시점 future는 true 또는 false")
    return errors


TABLE_BASED = ("latest", "last_n_years", "last_n_months", "since", "all", "same_month_last_year")


def _until_today(available: dict[str, list[int]], today: date) -> tuple[dict[str, list[int]], bool]:
    """오늘 이후 시점(장래추계의 미래 연도 · 달)을 뺀 수록 시점. (남은 시점, 뺀 것이 있나).
    다 빠지면(미래 시점만 있는 표) 그대로 둔다 — 그 표에는 미래 값밖에 없다."""
    limits = {"A": today.year, "F": today.year, "M": today.year * 100 + today.month,
              "Q": today.year * 100 + (today.month - 1) // 3 + 1}  # fmt: skip
    kept = {se: [p for p in ps if p <= limits.get(se, p)] for se, ps in available.items()}
    cut = any(len(kept[se]) != len(ps) for se, ps in available.items())
    if cut and not any(kept.values()):
        return available, False
    return kept, cut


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
    # 연도를 말하지 않은 시점(최신 · 최근 N년 · 그 해부터 · 전체)은 오늘까지의 자료로 센다
    # (12/07 세진: 장래추계 표의 '최신'이 2052가 되던 것). 사용자가 미래 · 추계를 원하면 계획이
    # future: true 를 적는다. 사용자가 말한 연도(year · range 등)는 그대로.
    future_cut = False
    if kind in TABLE_BASED and not spec.get("future"):
        available, future_cut = _until_today(available, today)
    got = _resolve(spec, kind, available, today)
    if future_cut and got.periods:
        extra = f"추계 표라 {today.year}년 이후의 미래 추계 시점은 빼고 오늘까지의 자료로 봄"
        got.note = f"{got.note}; {extra}" if got.note else extra
    return got


def _resolve(
    spec: dict[str, Any], kind: str, available: dict[str, list[int]], today: date
) -> Resolved:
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
    if kind in ("year", "range") and not years and months:
        return _months_of_years(spec, kind, months)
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


def _months_of_years(spec: dict[str, Any], kind: str, months: list[int]) -> Resolved:
    """연간 값이 없고 달별 값만 있는 표에서 연도 · 연도 범위를 그 해들의 달로 푼다.

    예: 법무부 1993~2009 월별 입국자 표의 '1997년'은 1997년 1~12월. by_year 를 켜 두면 값을 읽는
    쪽(exec/fetch)이 건수 · 금액을 해마다 더해 연간 값으로 낸다. 범위에서 달이 하나도 없는 해는
    missing 으로 알린다.
    """
    lo, hi = (spec["year"], spec["year"]) if kind == "year" else (spec["from"], spec["to"])
    got = [m for m in months if lo <= m // 100 <= hi]
    have = {m // 100 for m in got}
    missing = [y for y in range(lo, hi + 1) if y not in have]
    if not got:
        return Resolved("month", [], missing=missing, note="자료 없음")
    note = "연간 값이 없는 표라 그 해의 달별 값"
    if missing:
        note += f"; 없는 시점 {missing[0]}~{missing[-1]} 중 {len(missing)}개"
    return Resolved("month", got, missing=missing, note=note, by_year=True)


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
